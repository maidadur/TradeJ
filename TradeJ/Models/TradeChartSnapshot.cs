namespace TradeJ.Models;

/// <summary>
/// Candles around a trade, captured from MT5 at sync time so the journal chart keeps working
/// when MT5 / the bridge is offline or the broker has since dropped old M1 history.
/// </summary>
public class TradeChartSnapshot
{
    public int TradeId { get; set; }
    public Trade Trade { get; set; } = null!;

    public string Timeframe { get; set; } = "M1";

    /// <summary>JSON array of BarDto (time = unix seconds).</summary>
    public string BarsJson { get; set; } = "[]";

    public DateTime CreatedAt { get; set; } = DateTime.UtcNow;
}
