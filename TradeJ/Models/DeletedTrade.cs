namespace TradeJ.Models;

/// <summary>
/// Remembers an imported trade the user deleted, so the next sync or file import doesn't bring it
/// back. Applies to one account only: the same position can still be imported into another one.
/// </summary>
public class DeletedTrade
{
    public int AccountId { get; set; }
    public Account Account { get; set; } = null!;

    public string BrokerTradeId { get; set; } = string.Empty;
    public DateTime DeletedAt { get; set; } = DateTime.UtcNow;
}
