namespace TradeJ.DTOs;

public record TradeDto(
    int Id,
    int AccountId,
    string AccountName,
    string BrokerTradeId,
    string Symbol,
    string Direction,
    string Status,
    decimal EntryPrice,
    decimal? ExitPrice,
    DateTime EntryTime,
    DateTime? ExitTime,
    decimal? StopLoss,
    decimal? TakeProfit,
    decimal Volume,
    decimal GrossPnL,
    decimal Commission,
    decimal Swap,
    decimal NetPnL,
    decimal? RR,
    decimal? ActualRR,
    decimal? RiskPercent,
    string? Notes,
    string? Tags,
    bool IsRevoked,
    DateTime ImportedAt,
    List<int> TagIds,
    List<int> StrategyIds,
    int? MergedIntoTradeId,
    List<int> MergedTradeIds);

public record CreateTradeDto(
    int AccountId,
    string Symbol,
    string Direction,
    decimal Volume,
    decimal NetPnL,
    DateTime? EntryTime,
    decimal? EntryPrice,
    DateTime? ExitTime,
    decimal? ExitPrice,
    decimal? StopLoss,
    decimal? TakeProfit,
    decimal? Commission,
    decimal? Swap,
    string? Notes);

public record UpdateTradeMetricsDto(
    decimal? RR,
    decimal? ActualRR,
    decimal? RiskPercent);

public record UpdateTradeNotesDto(
    string? Notes,
    string? Tags);

public record UpdateTradeTagsDto(List<int> TagIds);

public record UpdateTradeStrategiesDto(List<int> StrategyIds);

public record UpdateTradeRevokedDto(bool IsRevoked);

public record DeleteTradesDto(List<int> TradeIds);

public record MergeTradesDto(List<int> TradeIds);

public record PagedResult<T>(
    List<T> Items,
    int TotalCount,
    int Page,
    int PageSize,
    int TotalPages);
