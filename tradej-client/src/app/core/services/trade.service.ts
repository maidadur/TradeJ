import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { CreateTradeDto, PagedResult, Trade, TradeFilter } from '../models/trade.model';

@Injectable({ providedIn: 'root' })
export class TradeService {
  private http = inject(HttpClient);
  private readonly apiUrl = '/api/trades';

  getTrades(filter: TradeFilter) {
    let params = new HttpParams()
      .set('page', filter.page ?? 1)
      .set('pageSize', filter.pageSize ?? 50);
    for (const id of filter.accountIds) {
      params = params.append('accountIds', id);
    }

    if (filter.symbol) params = params.set('symbol', filter.symbol);
    if (filter.direction) params = params.set('direction', filter.direction);
    if (filter.status) params = params.set('status', filter.status);
    if (filter.dateFrom) params = params.set('dateFrom', filter.dateFrom);
    if (filter.dateTo) params = params.set('dateTo', filter.dateTo);
    if (filter.sortBy) params = params.set('sortBy', filter.sortBy);
    if (filter.sortDesc !== undefined) params = params.set('sortDesc', filter.sortDesc);

    return this.http.get<PagedResult<Trade>>(this.apiUrl, { params });
  }

  getTrade(id: number) {
    return this.http.get<Trade>(`${this.apiUrl}/${id}`);
  }

  getSymbols(accountIds: number[]) {
    let params = new HttpParams();
    for (const id of accountIds) {
      params = params.append('accountIds', id);
    }
    return this.http.get<string[]>(`${this.apiUrl}/symbols`, { params });
  }

  createTrade(dto: CreateTradeDto) {
    return this.http.post<Trade>(this.apiUrl, dto);
  }

  deleteTrade(id: number) {
    return this.http.delete<void>(`${this.apiUrl}/${id}`);
  }

  deleteTrades(tradeIds: number[]) {
    return this.http.post<void>(`${this.apiUrl}/delete`, { tradeIds });
  }

  updateNotes(id: number, notes: string | null) {
    return this.http.patch<void>(`${this.apiUrl}/${id}/notes`, { notes, tags: null });
  }

  updateTagIds(id: number, tagIds: number[]) {
    return this.http.patch<void>(`${this.apiUrl}/${id}/tags`, { tagIds });
  }

  updateStrategyIds(id: number, strategyIds: number[]) {
    return this.http.patch<void>(`${this.apiUrl}/${id}/strategies`, { strategyIds });
  }

  updateMetrics(id: number, rr: number | null, actualRR: number | null, riskPercent: number | null) {
    return this.http.patch<void>(`${this.apiUrl}/${id}/metrics`, { rr, actualRR, riskPercent });
  }

  updateRevoked(id: number, isRevoked: boolean) {
    return this.http.patch<void>(`${this.apiUrl}/${id}/revoked`, { isRevoked });
  }

  mergeTrades(tradeIds: number[]) {
    return this.http.post<Trade>(`${this.apiUrl}/merge`, { tradeIds });
  }

  unmergeTrade(id: number) {
    return this.http.post<void>(`${this.apiUrl}/${id}/unmerge`, {});
  }

  exportCsv(filter: Partial<TradeFilter> & { accountIds: number[] }) {
    return this.http.get(`${this.apiUrl}/export/csv`, { params: this.exportParams(filter), responseType: 'blob', observe: 'response' });
  }

  exportPdf(filter: Partial<TradeFilter> & { accountIds: number[] }) {
    return this.http.get(`${this.apiUrl}/export/pdf`, { params: this.exportParams(filter), responseType: 'blob', observe: 'response' });
  }

  private exportParams(filter: Partial<TradeFilter> & { accountIds: number[] }): HttpParams {
    let params = new HttpParams();
    for (const id of filter.accountIds) {
      params = params.append('accountIds', id);
    }
    if (filter.symbol) params = params.set('symbol', filter.symbol);
    if (filter.direction) params = params.set('direction', filter.direction);
    if (filter.status) params = params.set('status', filter.status);
    if (filter.dateFrom) params = params.set('dateFrom', filter.dateFrom);
    if (filter.dateTo) params = params.set('dateTo', filter.dateTo);
    if (filter.sortBy) params = params.set('sortBy', filter.sortBy);
    if (filter.sortDesc !== undefined) params = params.set('sortDesc', filter.sortDesc);

    return params;
  }
}
