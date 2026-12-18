using System.Text.Json;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using TradeJ.Data;
using TradeJ.DTOs;
using TradeJ.Services;

namespace TradeJ.Controllers;

public record TradeChartDto(string Timeframe, List<BarDto> Bars);

[ApiController]
[Route("api/trades/{id:int}/chart")]
public class TradeChartController(AppDbContext db, TradeSnapshotService snapshots) : ControllerBase
{
    /// <summary>Stored candle snapshot for a trade; captured on demand from the bridge if it doesn't exist yet.</summary>
    [HttpGet]
    public async Task<ActionResult<TradeChartDto>> Get(int id)
    {
        var snap = await db.TradeChartSnapshots.AsNoTracking().FirstOrDefaultAsync(s => s.TradeId == id);

        if (snap is null)
        {
            var trade = await db.Trades.Include(t => t.Account).FirstOrDefaultAsync(t => t.Id == id);
            if (trade is null) return NotFound();

            var error = await snapshots.CaptureAsync(trade, trade.Account);
            if (error is not null) return NotFound(new { message = error });

            snap = await db.TradeChartSnapshots.AsNoTracking().FirstAsync(s => s.TradeId == id);
        }

        var bars = JsonSerializer.Deserialize<List<BarDto>>(snap.BarsJson) ?? [];
        return Ok(new TradeChartDto(snap.Timeframe, bars));
    }

    /// <summary>Re-fetches the snapshot from MT5 (e.g. after the exit time or SL/TP changed).</summary>
    [HttpPost("refresh")]
    public async Task<ActionResult<TradeChartDto>> Refresh(int id)
    {
        var trade = await db.Trades.Include(t => t.Account).FirstOrDefaultAsync(t => t.Id == id);
        if (trade is null) return NotFound();

        var error = await snapshots.CaptureAsync(trade, trade.Account);
        if (error is not null) return BadRequest(new { message = error });

        return await Get(id);
    }
}
