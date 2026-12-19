using System.Collections.Concurrent;
using System.Text.Json;
using Microsoft.EntityFrameworkCore;
using TradeJ.Data;
using TradeJ.DTOs;
using TradeJ.Models;

namespace TradeJ.Services;

/// <summary>
/// Captures candle snapshots for closed MT5 trades. Window/timeframe rules mirror the client's
/// trade-chart component so the stored picture matches what the live chart would have shown.
/// </summary>
public class TradeSnapshotService(AppDbContext db, MT5BarsService barsService, ILogger<TradeSnapshotService> logger)
{
    private const int MaxPerRun = 60;
    private static readonly TimeSpan MaxTradeAge = TimeSpan.FromDays(14);
    private static readonly TimeSpan RetryAfterFailure = TimeSpan.FromHours(6);

    // One capture pass at a time: auto-sync + manual sync would otherwise race on the same trades.
    private static readonly SemaphoreSlim RunGate = new(1, 1);
    // Trades the bridge could not deliver bars for (unknown symbol, no history...). Without this,
    // every sync re-sent the same doomed requests — each holds the bridge lock and sleeps 1.5 s.
    private static readonly ConcurrentDictionary<int, DateTime> RetryNotBefore = new();

    /// <summary>Snapshots recently closed trades of an account that don't have one yet.</summary>
    public async Task<int> CaptureMissingAsync(Account account, CancellationToken ct = default)
    {
        if (string.IsNullOrWhiteSpace(account.MT5Server) || string.IsNullOrWhiteSpace(account.MT5InvestorPassword))
            return 0;

        if (!await RunGate.WaitAsync(0, ct)) return 0;
        try
        {
            return await CaptureMissingCoreAsync(account, ct);
        }
        finally { RunGate.Release(); }
    }

    private async Task<int> CaptureMissingCoreAsync(Account account, CancellationToken ct)
    {
        var now   = DateTime.UtcNow;
        var since = now - MaxTradeAge;
        var trades = await db.Trades
            .Where(t => t.AccountId == account.Id
                     && t.Status == TradeStatus.Closed
                     && t.ExitTime != null
                     && t.ExitTime >= since
                     && t.MergedIntoTradeId == null
                     && !db.TradeChartSnapshots.Any(s => s.TradeId == t.Id))
            .OrderByDescending(t => t.ExitTime)
            .Take(MaxPerRun * 3)
            .ToListAsync(ct);

        trades = trades
            .Where(t => !RetryNotBefore.TryGetValue(t.Id, out var next) || next <= now)
            .Take(MaxPerRun)
            .ToList();

        var captured = 0;
        foreach (var trade in trades)
        {
            if (ct.IsCancellationRequested) break;
            var error = await CaptureAsync(trade, account);
            if (error is null) { captured++; RetryNotBefore.TryRemove(trade.Id, out _); continue; }

            // Bridge down / MT5 closed: the rest would fail the same way — try again next sync.
            logger.LogDebug("Chart snapshot skipped for trade {Id}: {Error}", trade.Id, error);
            if (error.StartsWith("Cannot connect") || error.Contains("timed out") || error.Contains("not running")) break;
            RetryNotBefore[trade.Id] = DateTime.UtcNow + RetryAfterFailure;
        }

        if (captured > 0)
            logger.LogInformation("Captured {Count} chart snapshot(s) for [{Name}].", captured, account.Name);
        return captured;
    }

    /// <summary>Fetches and stores the snapshot for one trade. Returns an error message, or null on success.</summary>
    public async Task<string?> CaptureAsync(Trade trade, Account account)
    {
        if (trade.ExitTime is null)
            return "Trade is still open.";
        if (string.IsNullOrWhiteSpace(account.MT5Server) || string.IsNullOrWhiteSpace(account.MT5InvestorPassword))
            return "Chart requires the local MT5 bridge — configure MT5 Server + Investor Password for this account.";

        // EF/SQLite returns Kind=Unspecified; the values are UTC.
        var entry = DateTime.SpecifyKind(trade.EntryTime, DateTimeKind.Utc);
        var exit  = DateTime.SpecifyKind(trade.ExitTime.Value, DateTimeKind.Utc);

        var (timeframe, minPadding) = Pick(exit - entry);
        var padding = TimeSpan.FromTicks(Math.Max((exit - entry).Ticks / 5, minPadding.Ticks));

        var result = await barsService.GetBarsAsync(
            account.AccountNumber, account.MT5InvestorPassword, account.MT5Server,
            trade.Symbol, timeframe, entry - padding, exit + padding);

        if (result.Error is not null) return result.Error;
        if (result.Bars.Count == 0) return "MT5 returned no bars for this period.";

        var json = JsonSerializer.Serialize(result.Bars);
        var existing = await db.TradeChartSnapshots.FindAsync(trade.Id);
        if (existing is null)
        {
            db.TradeChartSnapshots.Add(new TradeChartSnapshot
            {
                TradeId = trade.Id, Timeframe = timeframe, BarsJson = json
            });
        }
        else
        {
            existing.Timeframe = timeframe;
            existing.BarsJson  = json;
            existing.CreatedAt = DateTime.UtcNow;
        }
        await db.SaveChangesAsync();
        return null;
    }

    private static (string Timeframe, TimeSpan MinPadding) Pick(TimeSpan duration) => duration switch
    {
        _ when duration < TimeSpan.FromHours(2) => ("M1", TimeSpan.FromMinutes(30)),
        _ when duration < TimeSpan.FromDays(1)  => ("M5", TimeSpan.FromHours(2)),
        _ when duration < TimeSpan.FromDays(5)  => ("H1", TimeSpan.FromHours(24)),
        _                                       => ("D1", TimeSpan.FromDays(14)),
    };
}
