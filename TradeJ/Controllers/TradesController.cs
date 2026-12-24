using System.Text;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using TradeJ.Data;
using TradeJ.DTOs;
using TradeJ.Models;

namespace TradeJ.Controllers;

[ApiController]
[Route("api/[controller]")]
public class TradesController(AppDbContext db) : ControllerBase
{
    [HttpGet]
    public async Task<ActionResult<PagedResult<TradeDto>>> GetAll(
        [FromQuery] int[] accountIds,
        [FromQuery] int page = 1,
        [FromQuery] int pageSize = 50,
        [FromQuery] string? symbol = null,
        [FromQuery] string? direction = null,
        [FromQuery] string? status = null,
        [FromQuery] DateTime? dateFrom = null,
        [FromQuery] DateTime? dateTo = null,
        [FromQuery] string? sortBy = "entryTime",
        [FromQuery] bool sortDesc = false)
    {
        if (page < 1) page = 1;
        if (pageSize < 1 || pageSize > 500) pageSize = 50;

        var query = db.Trades
            .Include(t => t.Account)
            .Include(t => t.TradeTags)
            .Include(t => t.TradeStrategies)
            .Include(t => t.MergedTrades)
            .Where(t => accountIds.Contains(t.AccountId) && t.MergedIntoTradeId == null);

        if (!string.IsNullOrWhiteSpace(symbol))
            query = query.Where(t => t.Symbol.ToLower().Contains(symbol.ToLower()));

        if (!string.IsNullOrWhiteSpace(direction) &&
            Enum.TryParse<Models.TradeDirection>(direction, true, out var dir))
            query = query.Where(t => t.Direction == dir);

        if (!string.IsNullOrWhiteSpace(status) &&
            Enum.TryParse<Models.TradeStatus>(status, true, out var st))
            query = query.Where(t => t.Status == st);

        if (dateFrom.HasValue)
            query = query.Where(t => t.EntryTime >= dateFrom.Value);

        if (dateTo.HasValue)
        {
            var toExclusive = dateTo.Value.Date.AddDays(1);
            query = query.Where(t => t.EntryTime < toExclusive);
        }

        query = (sortBy?.ToLower(), sortDesc) switch
        {
            ("entrytime", false)  => query.OrderBy(t => t.EntryTime),
            ("entrytime", true)   => query.OrderByDescending(t => t.EntryTime),
            ("netpnl", false)     => query.OrderBy(t => t.NetPnL),
            ("netpnl", true)      => query.OrderByDescending(t => t.NetPnL),
            ("symbol", false)     => query.OrderBy(t => t.Symbol),
            ("symbol", true)      => query.OrderByDescending(t => t.Symbol),
            _                     => query.OrderByDescending(t => t.EntryTime)
        };

        var totalCount = await query.CountAsync();
        var totalPages = (int)Math.Ceiling((double)totalCount / pageSize);

        var baseUrl = $"{Request.Scheme}://{Request.Host}";

        var items = await query
            .Skip((page - 1) * pageSize)
            .Take(pageSize)
            .Select(t => MapToDto(t, baseUrl))
            .ToListAsync();

        return Ok(new PagedResult<TradeDto>(items, totalCount, page, pageSize, totalPages));
    }

    [HttpGet("symbols")]
    public async Task<ActionResult<List<string>>> GetSymbols([FromQuery] int[] accountIds)
    {
        var query = db.Trades.AsQueryable();
        if (accountIds.Length > 0)
            query = query.Where(t => accountIds.Contains(t.AccountId));

        var symbols = await query
            .Select(t => t.Symbol)
            .Distinct()
            .OrderBy(s => s)
            .ToListAsync();

        return Ok(symbols);
    }

    [HttpGet("{id:int}")]
    public async Task<ActionResult<TradeDto>> GetById(int id)
    {
        var t = await db.Trades
            .Include(t => t.Account)
            .Include(t => t.TradeTags)
            .Include(t => t.TradeStrategies)
            .Include(t => t.MergedTrades)
            .FirstOrDefaultAsync(t => t.Id == id);

        if (t is null) return NotFound();

        var baseUrl = $"{Request.Scheme}://{Request.Host}";
        return Ok(MapToDto(t, baseUrl));
    }

    [HttpPost]
    public async Task<ActionResult<TradeDto>> Create([FromBody] CreateTradeDto dto)
    {
        if (!await db.Accounts.AnyAsync(a => a.Id == dto.AccountId))
            return BadRequest("Account not found.");

        if (!Enum.TryParse<TradeDirection>(dto.Direction, true, out var direction))
            return BadRequest("Invalid direction.");

        var commission = dto.Commission ?? 0;
        var swap = dto.Swap ?? 0;
        var entryTime = dto.EntryTime ?? dto.ExitTime ?? DateTime.UtcNow;

        var trade = new Models.Trade
        {
            AccountId = dto.AccountId,
            BrokerTradeId = $"MANUAL-{Guid.NewGuid():N}",
            Symbol = dto.Symbol,
            Direction = direction,
            Status = TradeStatus.Closed,
            EntryPrice = dto.EntryPrice ?? 0,
            ExitPrice = dto.ExitPrice,
            EntryTime = entryTime,
            ExitTime = dto.ExitTime ?? entryTime,
            StopLoss = dto.StopLoss,
            TakeProfit = dto.TakeProfit,
            Volume = dto.Volume,
            GrossPnL = dto.NetPnL - commission - swap,
            Commission = commission,
            Swap = swap,
            NetPnL = dto.NetPnL,
            Notes = dto.Notes,
            ImportedAt = DateTime.UtcNow,
        };

        db.Trades.Add(trade);
        await db.SaveChangesAsync();

        var result = await db.Trades
            .Include(t => t.Account)
            .Include(t => t.TradeTags)
            .Include(t => t.TradeStrategies)
            .Include(t => t.MergedTrades)
            .FirstAsync(t => t.Id == trade.Id);

        var baseUrl = $"{Request.Scheme}://{Request.Host}";
        return CreatedAtAction(nameof(GetById), new { id = trade.Id }, MapToDto(result, baseUrl));
    }

    [HttpDelete("{id:int}")]
    public async Task<IActionResult> Delete(int id)
    {
        if (!await db.Trades.AnyAsync(t => t.Id == id)) return NotFound();
        return await DeleteTradesAsync([id]);
    }

    /// <summary>Deletes several trades at once: either all of them or none.</summary>
    [HttpPost("delete")]
    public async Task<IActionResult> DeleteMany([FromBody] DeleteTradesDto dto)
    {
        var ids = (dto.TradeIds ?? []).Distinct().ToList();
        if (ids.Count == 0) return BadRequest("Select at least 1 trade to delete.");
        return await DeleteTradesAsync(ids);
    }

    private async Task<IActionResult> DeleteTradesAsync(List<int> ids)
    {
        var trades = await db.Trades
            .Include(t => t.MergedTrades)
            .Where(t => ids.Contains(t.Id))
            .ToListAsync();

        if (trades.Any(t => t.MergedTrades.Count > 0 || t.MergedIntoTradeId != null))
            return BadRequest("Undo the merge before deleting a merged trade.");

        // Imported trades would come back with the next sync, so remember that they were deleted.
        db.DeletedTrades.AddRange(trades
            .Where(t => !t.BrokerTradeId.StartsWith("MANUAL-"))
            .Select(t => new DeletedTrade { AccountId = t.AccountId, BrokerTradeId = t.BrokerTradeId }));

        db.Trades.RemoveRange(trades);
        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpGet("export/csv")]
    public async Task<IActionResult> ExportCsv(
        [FromQuery] int[] accountIds,
        [FromQuery] string? symbol = null,
        [FromQuery] string? direction = null,
        [FromQuery] string? status = null,
        [FromQuery] DateTime? dateFrom = null,
        [FromQuery] DateTime? dateTo = null,
        [FromQuery] string? sortBy = "entryTime",
        [FromQuery] bool sortDesc = true)
    {
        var query = BuildExportQuery(accountIds, symbol, direction, status, dateFrom, dateTo, sortBy, sortDesc);
        var trades = await query.ToListAsync();
        return CsvResult(trades);
    }

    [HttpGet("export/pdf")]
    public async Task<IActionResult> ExportPdf(
        [FromQuery] int[] accountIds,
        [FromQuery] string? symbol = null,
        [FromQuery] string? direction = null,
        [FromQuery] string? status = null,
        [FromQuery] DateTime? dateFrom = null,
        [FromQuery] DateTime? dateTo = null,
        [FromQuery] string? sortBy = "entryTime",
        [FromQuery] bool sortDesc = true)
    {
        var query = BuildExportQuery(accountIds, symbol, direction, status, dateFrom, dateTo, sortBy, sortDesc);
        var total = await query.CountAsync();
        var trades = await query.Take(Services.TradePdfExporter.MaxTrades).ToListAsync();

        var parts = new List<string>();
        if (!string.IsNullOrWhiteSpace(symbol)) parts.Add($"symbol~{symbol}");
        if (!string.IsNullOrWhiteSpace(direction)) parts.Add($"direction={direction}");
        if (!string.IsNullOrWhiteSpace(status)) parts.Add($"status={status}");
        if (dateFrom.HasValue) parts.Add($"from {dateFrom:yyyy-MM-dd}");
        if (dateTo.HasValue) parts.Add($"to {dateTo:yyyy-MM-dd}");
        var summary = "Filters: " + (parts.Count > 0 ? string.Join(", ", parts) : "none");

        var bytes = Services.TradePdfExporter.Build(trades, total, summary);
        return File(bytes, "application/pdf", $"trades_{DateTime.UtcNow:yyyyMMdd_HHmmss}.pdf");
    }

    private IQueryable<Trade> BuildExportQuery(
        int[] accountIds, string? symbol, string? direction, string? status,
        DateTime? dateFrom, DateTime? dateTo, string? sortBy, bool sortDesc)
    {
        var query = db.Trades
            .Include(t => t.Account)
            .Include(t => t.TradeTags).ThenInclude(tt => tt.Tag)
            .Include(t => t.TradeStrategies).ThenInclude(ts => ts.Strategy)
            .Where(t => t.MergedIntoTradeId == null);

        if (accountIds.Length > 0)
            query = query.Where(t => accountIds.Contains(t.AccountId));

        if (!string.IsNullOrWhiteSpace(symbol))
            query = query.Where(t => t.Symbol.ToLower().Contains(symbol.ToLower()));

        if (!string.IsNullOrWhiteSpace(direction) &&
            Enum.TryParse<Models.TradeDirection>(direction, true, out var dir))
            query = query.Where(t => t.Direction == dir);

        if (!string.IsNullOrWhiteSpace(status) &&
            Enum.TryParse<Models.TradeStatus>(status, true, out var st))
            query = query.Where(t => t.Status == st);

        if (dateFrom.HasValue)
            query = query.Where(t => t.EntryTime >= dateFrom.Value);

        if (dateTo.HasValue)
        {
            var toExclusive = dateTo.Value.Date.AddDays(1);
            query = query.Where(t => t.EntryTime < toExclusive);
        }

        query = (sortBy?.ToLower(), sortDesc) switch
        {
            ("entrytime", false) => query.OrderBy(t => t.EntryTime),
            ("entrytime", true)  => query.OrderByDescending(t => t.EntryTime),
            ("netpnl", false)    => query.OrderBy(t => t.NetPnL),
            ("netpnl", true)     => query.OrderByDescending(t => t.NetPnL),
            ("symbol", false)    => query.OrderBy(t => t.Symbol),
            ("symbol", true)     => query.OrderByDescending(t => t.Symbol),
            _                    => query.OrderByDescending(t => t.EntryTime)
        };

        return query;
    }

    private IActionResult CsvResult(List<Trade> trades)
    {
        var sb = new StringBuilder();
        sb.AppendLine("Id,AccountId,AccountName,BrokerTradeId,Symbol,Direction,Status," +
                      "EntryTime,ExitTime,EntryPrice,ExitPrice,Volume," +
                      "GrossPnL,Commission,Swap,NetPnL," +
                      "Tags,Strategies,Notes,ImportedAt");

        foreach (var t in trades)
        {
            var tagNames  = t.TradeTags?.Select(tt => tt.Tag?.Name ?? "").Where(n => n != "").ToList() ?? [];
            var stratNames = t.TradeStrategies?.Select(ts => ts.Strategy?.Name ?? "").Where(n => n != "").ToList() ?? [];
            var notes = StripHtml(t.Notes ?? "");

            sb.AppendLine(string.Join(",", [
                CsvField(t.Id.ToString()),
                CsvField(t.AccountId.ToString()),
                CsvField(t.Account?.Name ?? ""),
                CsvField(t.BrokerTradeId),
                CsvField(t.Symbol),
                CsvField(t.Direction.ToString()),
                CsvField(t.Status.ToString()),
                CsvField(t.EntryTime.ToString("yyyy-MM-dd HH:mm:ss")),
                CsvField(t.ExitTime?.ToString("yyyy-MM-dd HH:mm:ss") ?? ""),
                CsvField(t.EntryPrice.ToString("F8")),
                CsvField(t.ExitPrice?.ToString("F8") ?? ""),
                CsvField(t.Volume.ToString("F8")),
                CsvField(t.GrossPnL.ToString("F2")),
                CsvField(t.Commission.ToString("F2")),
                CsvField(t.Swap.ToString("F2")),
                CsvField(t.NetPnL.ToString("F2")),
                CsvField(string.Join("; ", tagNames)),
                CsvField(string.Join("; ", stratNames)),
                CsvField(notes),
                CsvField(t.ImportedAt.ToString("yyyy-MM-dd HH:mm:ss"))
            ]));
        }

        var bytes = Encoding.UTF8.GetPreamble().Concat(Encoding.UTF8.GetBytes(sb.ToString())).ToArray();
        return File(bytes, "text/csv", $"trades_{DateTime.UtcNow:yyyyMMdd_HHmmss}.csv");
    }

    private static string CsvField(string value)
    {
        if (value.Contains(',') || value.Contains('"') || value.Contains('\n') || value.Contains('\r'))
            return $"\"{value.Replace("\"", "\"\"")}\"";
        return value;
    }

    private static string StripHtml(string html)
    {
        if (string.IsNullOrEmpty(html)) return "";
        // Remove script/style blocks
        html = Regex.Replace(html, @"<(script|style)[^>]*>.*?</(script|style)>", "", RegexOptions.IgnoreCase | RegexOptions.Singleline);
        // Remove img tags (screenshots)
        html = Regex.Replace(html, @"<img[^>]*>", "", RegexOptions.IgnoreCase);
        // Replace block tags with newlines
        html = Regex.Replace(html, @"<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", RegexOptions.IgnoreCase);
        // Remove remaining tags
        html = Regex.Replace(html, @"<[^>]+>", "", RegexOptions.IgnoreCase);
        // Decode common HTML entities
        html = html.Replace("&amp;", "&").Replace("&lt;", "<").Replace("&gt;", ">")
                   .Replace("&nbsp;", " ").Replace("&quot;", "\"").Replace("&#39;", "'");
        // Collapse excessive whitespace
        html = Regex.Replace(html, @"[ \t]+", " ");
        // Flatten newlines to keep each CSV row on a single physical line
        html = Regex.Replace(html, @"\s*[\r\n]+\s*", " / ");
        return html.Trim();
    }

    [HttpPatch("{id:int}/strategies")]
    public async Task<IActionResult> UpdateStrategies(int id, [FromBody] UpdateTradeStrategiesDto dto)
    {
        var trade = await db.Trades
            .Include(t => t.TradeStrategies)
            .FirstOrDefaultAsync(t => t.Id == id);
        if (trade is null) return NotFound();

        db.TradeStrategies.RemoveRange(trade.TradeStrategies);
        foreach (var stratId in dto.StrategyIds)
            db.TradeStrategies.Add(new TradeStrategy { TradeId = id, StrategyId = stratId });

        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpPatch("{id:int}/tags")]
    public async Task<IActionResult> UpdateTags(int id, [FromBody] UpdateTradeTagsDto dto)
    {
        var trade = await db.Trades
            .Include(t => t.TradeTags)
            .FirstOrDefaultAsync(t => t.Id == id);
        if (trade is null) return NotFound();

        db.TradeTags.RemoveRange(trade.TradeTags);
        foreach (var tagId in dto.TagIds)
            db.TradeTags.Add(new TradeTag { TradeId = id, TagId = tagId });

        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpPatch("{id:int}/notes")]
    public async Task<IActionResult> UpdateNotes(int id, [FromBody] UpdateTradeNotesDto dto)
    {
        var trade = await db.Trades.FindAsync(id);
        if (trade is null) return NotFound();

        trade.Notes = dto.Notes;
        trade.Tags  = dto.Tags;
        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpPatch("{id:int}/metrics")]
    public async Task<IActionResult> UpdateMetrics(int id, [FromBody] UpdateTradeMetricsDto dto)
    {
        var trade = await db.Trades.FindAsync(id);
        if (trade is null) return NotFound();

        trade.RR           = dto.RR;
        trade.ActualRR     = dto.ActualRR;
        trade.RiskPercent  = dto.RiskPercent;
        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpPatch("{id:int}/revoked")]
    public async Task<IActionResult> UpdateRevoked(int id, [FromBody] UpdateTradeRevokedDto dto)
    {
        var trade = await db.Trades.FindAsync(id);
        if (trade is null) return NotFound();

        trade.IsRevoked = dto.IsRevoked;
        await db.SaveChangesAsync();
        return NoContent();
    }

    [HttpPost("merge")]
    public async Task<ActionResult<TradeDto>> Merge([FromBody] MergeTradesDto dto)
    {
        var ids = (dto.TradeIds ?? []).Distinct().ToList();
        if (ids.Count < 2) return BadRequest("Select at least 2 trades to merge.");

        var trades = await db.Trades
            .Include(t => t.TradeTags)
            .Include(t => t.TradeStrategies)
            .Where(t => ids.Contains(t.Id))
            .ToListAsync();

        if (trades.Count != ids.Count) return NotFound("One or more trades not found.");

        if (trades.Any(t => t.MergedIntoTradeId != null))
            return BadRequest("One or more selected trades are already part of a merge.");

        var isAlreadyMergeParent = await db.Trades
            .AnyAsync(t => t.MergedIntoTradeId != null && ids.Contains(t.MergedIntoTradeId!.Value));
        if (isAlreadyMergeParent)
            return BadRequest("One or more selected trades already contain merged trades.");

        if (trades.Any(t => t.Status == TradeStatus.Cancelled))
            return BadRequest("Cancelled trades cannot be merged.");

        var accountId = trades[0].AccountId;
        var symbol = trades[0].Symbol;
        var direction = trades[0].Direction;
        if (trades.Any(t => t.AccountId != accountId || t.Symbol != symbol || t.Direction != direction))
            return BadRequest("Trades must share the same account, symbol, and direction to merge.");

        var totalVolume = trades.Sum(t => t.Volume);
        var allClosed = trades.All(t => t.Status == TradeStatus.Closed && t.ExitPrice.HasValue);

        var merged = new Models.Trade
        {
            AccountId = accountId,
            BrokerTradeId = $"MERGE-{Guid.NewGuid():N}",
            Symbol = symbol,
            Direction = direction,
            Status = allClosed ? TradeStatus.Closed : TradeStatus.Open,
            EntryPrice = totalVolume > 0
                ? trades.Sum(t => t.EntryPrice * t.Volume) / totalVolume
                : trades.Average(t => t.EntryPrice),
            ExitPrice = allClosed && totalVolume > 0
                ? trades.Sum(t => t.ExitPrice!.Value * t.Volume) / totalVolume
                : null,
            EntryTime = trades.Min(t => t.EntryTime),
            ExitTime = allClosed ? trades.Max(t => t.ExitTime) : null,
            Volume = totalVolume,
            GrossPnL = trades.Sum(t => t.GrossPnL),
            Commission = trades.Sum(t => t.Commission),
            Swap = trades.Sum(t => t.Swap),
            NetPnL = trades.Sum(t => t.NetPnL),
            Notes = string.Join("<hr/>", trades.Where(t => !string.IsNullOrWhiteSpace(t.Notes)).Select(t => t.Notes)),
            ImportedAt = DateTime.UtcNow,
        };

        foreach (var tagId in trades.SelectMany(t => t.TradeTags.Select(tt => tt.TagId)).Distinct())
            merged.TradeTags.Add(new TradeTag { TagId = tagId });
        foreach (var stratId in trades.SelectMany(t => t.TradeStrategies.Select(ts => ts.StrategyId)).Distinct())
            merged.TradeStrategies.Add(new TradeStrategy { StrategyId = stratId });

        db.Trades.Add(merged);
        await db.SaveChangesAsync();

        foreach (var t in trades) t.MergedIntoTradeId = merged.Id;
        await db.SaveChangesAsync();

        var result = await db.Trades
            .Include(t => t.Account)
            .Include(t => t.TradeTags)
            .Include(t => t.TradeStrategies)
            .Include(t => t.MergedTrades)
            .FirstAsync(t => t.Id == merged.Id);

        var baseUrl = $"{Request.Scheme}://{Request.Host}";
        return Ok(MapToDto(result, baseUrl));
    }

    [HttpPost("{id:int}/unmerge")]
    public async Task<IActionResult> Unmerge(int id)
    {
        var merged = await db.Trades
            .Include(t => t.MergedTrades)
            .FirstOrDefaultAsync(t => t.Id == id);
        if (merged is null) return NotFound();
        if (merged.MergedTrades.Count == 0) return BadRequest("Trade is not a merge result.");

        foreach (var child in merged.MergedTrades) child.MergedIntoTradeId = null;
        db.Trades.Remove(merged);
        await db.SaveChangesAsync();
        return NoContent();
    }

    private static TradeDto MapToDto(Models.Trade t, string baseUrl) => new(
        t.Id,
        t.AccountId,
        t.Account.Name,
        t.BrokerTradeId,
        t.Symbol,
        t.Direction.ToString(),
        t.Status.ToString(),
        t.EntryPrice,
        t.ExitPrice,
        t.EntryTime,
        t.ExitTime,
        t.StopLoss,
        t.TakeProfit,
        t.Volume,
        t.GrossPnL,
        t.Commission,
        t.Swap,
        t.NetPnL,
        t.RR,
        t.ActualRR,
        t.RiskPercent,
        t.Notes,
        t.Tags,
        t.IsRevoked,
        t.ImportedAt,
        t.TradeTags?.Select(tt => tt.TagId).ToList() ?? [],
        t.TradeStrategies?.Select(ts => ts.StrategyId).ToList() ?? [],
        t.MergedIntoTradeId,
        t.MergedTrades?.Select(m => m.Id).ToList() ?? []
    );
}
