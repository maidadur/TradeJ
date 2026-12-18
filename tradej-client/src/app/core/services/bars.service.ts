import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Bar, Timeframe, TradeChartSnapshot } from '../models/bar.model';

@Injectable({ providedIn: 'root' })
export class BarsService {
  private http = inject(HttpClient);
  private readonly apiUrl = '/api/bars';

  getBars(accountId: number, symbol: string, timeframe: Timeframe, from: string, to: string) {
    const params = new HttpParams()
      .set('accountId', accountId)
      .set('symbol', symbol)
      .set('timeframe', timeframe)
      .set('from', from)
      .set('to', to);

    return this.http.get<Bar[]>(this.apiUrl, { params });
  }

  /** Candles stored with the trade at sync time. Server captures them on demand if missing. */
  getTradeSnapshot(tradeId: number) {
    return this.http.get<TradeChartSnapshot>(`/api/trades/${tradeId}/chart`);
  }

  /** Re-fetch the stored candles from MT5. */
  refreshTradeSnapshot(tradeId: number) {
    return this.http.post<TradeChartSnapshot>(`/api/trades/${tradeId}/chart/refresh`, {});
  }
}
