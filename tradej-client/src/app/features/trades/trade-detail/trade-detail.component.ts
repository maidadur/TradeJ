import { Component, OnInit, OnDestroy, HostListener, inject, signal, computed } from '@angular/core';
import { CommonModule } from '@angular/common';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { FormsModule } from '@angular/forms';
import { ButtonModule } from 'primeng/button';
import { TagModule } from 'primeng/tag';
import { EditorModule } from 'primeng/editor';
import { InputTextModule } from 'primeng/inputtext';
import { InputNumberModule } from 'primeng/inputnumber';
import { ToastModule } from 'primeng/toast';
import { ConfirmDialogModule } from 'primeng/confirmdialog';
import { MessageService, ConfirmationService } from 'primeng/api';
import { Subject, debounceTime, takeUntil } from 'rxjs';
import { Trade } from '../../../core/models/trade.model';
import { TradeService } from '../../../core/services/trade.service';
import { TradeNavigationService } from '../../../core/services/trade-navigation.service';
import { TagPickerComponent } from './tag-picker/tag-picker.component';
import { StrategyPickerComponent } from './strategy-picker/strategy-picker.component';
import { TradeChartComponent } from './trade-chart/trade-chart.component';

@Component({
  selector: 'app-trade-detail',
  standalone: true,
  imports: [
    CommonModule, FormsModule, RouterLink,
    ButtonModule, TagModule, EditorModule, InputTextModule, InputNumberModule,
    ToastModule, ConfirmDialogModule, TagPickerComponent, StrategyPickerComponent, TradeChartComponent
  ],
  providers: [MessageService, ConfirmationService],
  templateUrl: './trade-detail.component.html',
  styleUrl: './trade-detail.component.scss'
})
export class TradeDetailComponent implements OnInit, OnDestroy {
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private tradeService = inject(TradeService);
  private tradeNavService = inject(TradeNavigationService);
  private messageService = inject(MessageService);
  private confirmService = inject(ConfirmationService);
  private destroy$ = new Subject<void>();
  private notesChanged$ = new Subject<string>();

  trade = signal<Trade | null>(null);
  loading = signal(false);
  saving = signal(false);

  prevId = computed(() => {
    const t = this.trade();
    return t ? this.tradeNavService.getPrevId(t.id) : null;
  });

  nextId = computed(() => {
    const t = this.trade();
    return t ? this.tradeNavService.getNextId(t.id) : null;
  });

  navPosition = computed(() => {
    const t = this.trade();
    return t ? this.tradeNavService.getPosition(t.id) : null;
  });

  notesHtml = '';
  linkedImages = signal<string[]>([]);
  lightboxSrc = signal<string | null>(null);

  // Metrics editing state
  metricsRR: number | null = null;
  metricsActualRR: number | null = null;
  metricsRiskPercent: number | null = null;
  savingMetrics = signal(false);
  savingRevoked = signal(false);
  unmerging = signal(false);
  deleting = signal(false);

  // Merged trades and their originals can only be deleted after undoing the merge.
  canDelete = computed(() => {
    const t = this.trade();
    return !!t && !t.mergedTradeIds?.length && !t.mergedIntoTradeId;
  });

  ngOnInit(): void {
    this.route.paramMap.pipe(takeUntil(this.destroy$)).subscribe(params => {
      const id = Number(params.get('id'));
      this.loadTrade(id);
    });

    // Auto-save notes with debounce
    this.notesChanged$.pipe(
      debounceTime(1200),
      takeUntil(this.destroy$)
    ).subscribe(html => {
      this.saveNotes(html);
    });
  }

  ngOnDestroy(): void {
    this.destroy$.next();
    this.destroy$.complete();
  }

  loadTrade(id: number): void {
    this.loading.set(true);
    this.tradeService.getTrade(id).subscribe({
      next: trade => {
        this.trade.set(trade);
        this.notesHtml = trade.notes ?? '';
        this.linkedImages.set(this.extractImageLinks(this.notesHtml));
        this.metricsRR = trade.rr ?? null;
        this.metricsActualRR = trade.actualRR ?? null;
        this.metricsRiskPercent = trade.riskPercent ?? null;
        this.loading.set(false);
      },
      error: () => this.loading.set(false)
    });
  }

  onNotesChange(html: string): void {
    this.linkedImages.set(this.extractImageLinks(html));
    this.notesChanged$.next(html);
  }

  // Hyperlinks (or bare URLs) in notes that point to an image get previewed under the editor.
  private extractImageLinks(html: string): string[] {
    const imgUrl = /^https?:\/\/[^\s"'<>]+?\.(?:png|jpe?g|gif|webp|bmp|svg|avif)(?:[?#][^\s"'<>]*)?$/i;
    // TradingView snapshot pages (tradingview.com/x/<id>) map to s3.tradingview.com/snapshots/<first char lowercased>/<id>.png
    const tvSnapshot = /^https?:\/\/(?:www\.)?tradingview\.com\/x\/([A-Za-z0-9]+)\/?(?:[?#].*)?$/i;
    const toImage = (url: string): string | null => {
      const tv = tvSnapshot.exec(url);
      if (tv) return `https://s3.tradingview.com/snapshots/${tv[1][0].toLowerCase()}/${tv[1]}.png`;
      return imgUrl.test(url) ? url : null;
    };
    const doc = new DOMParser().parseFromString(html ?? '', 'text/html');
    const urls = new Set<string>();
    doc.querySelectorAll('a[href]').forEach(a => {
      const img = toImage((a.getAttribute('href') ?? '').trim());
      if (img) urls.add(img);
    });
    (doc.body.textContent ?? '').split(/\s+/).forEach(w => {
      const img = toImage(w);
      if (img) urls.add(img);
    });
    return [...urls];
  }

  openLightbox(src: string): void {
    this.lightboxSrc.set(src);
  }

  onNotesClick(event: MouseEvent): void {
    const target = event.target as HTMLElement;
    if (target.tagName === 'IMG') {
      this.lightboxSrc.set((target as HTMLImageElement).src);
    }
  }

  closeLightbox(): void {
    this.lightboxSrc.set(null);
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.closeLightbox();
  }

  saveNotes(html: string): void {
    const t = this.trade();
    if (!t) return;
    this.saving.set(true);
    this.tradeService.updateNotes(t.id, html).subscribe({
      next: () => { this.saving.set(false); },
      error: () => this.saving.set(false)
    });
  }

  saveMetrics(): void {
    const t = this.trade();
    if (!t) return;
    this.savingMetrics.set(true);
    this.tradeService.updateMetrics(t.id, this.metricsRR, this.metricsActualRR, this.metricsRiskPercent).subscribe({
      next: () => {
        this.savingMetrics.set(false);
        this.trade.update(tr => tr ? {
          ...tr,
          rr: this.metricsRR,
          actualRR: this.metricsActualRR,
          riskPercent: this.metricsRiskPercent
        } : tr);
        this.messageService.add({ severity: 'success', summary: 'Saved', detail: 'Metrics updated', life: 2000 });
      },
      error: () => this.savingMetrics.set(false)
    });
  }

  toggleRevoked(): void {
    const t = this.trade();
    if (!t) return;
    const isRevoked = !t.isRevoked;
    this.savingRevoked.set(true);
    this.tradeService.updateRevoked(t.id, isRevoked).subscribe({
      next: () => {
        this.savingRevoked.set(false);
        this.trade.update(tr => tr ? { ...tr, isRevoked } : tr);
        this.messageService.add({
          severity: isRevoked ? 'warn' : 'success',
          summary: isRevoked ? 'Trade revoked' : 'Trade restored',
          detail: isRevoked ? 'Excluded from statistics' : 'Included in statistics again',
          life: 2500
        });
      },
      error: () => this.savingRevoked.set(false)
    });
  }

  unmergeTrade(): void {
    const t = this.trade();
    if (!t || !t.mergedTradeIds?.length) return;
    this.unmerging.set(true);
    this.tradeService.unmergeTrade(t.id).subscribe({
      next: () => {
        this.messageService.add({ severity: 'success', summary: 'Merge undone', detail: 'Original trades are restored to the list.', life: 3000 });
        this.router.navigate(['/trades']);
      },
      error: (err) => {
        this.unmerging.set(false);
        const detail = err.error?.message ?? err.error ?? 'Could not undo merge.';
        this.messageService.add({ severity: 'error', summary: 'Unmerge failed', detail, life: 5000 });
      }
    });
  }

  goToTrade(id: number): void {
    this.router.navigate(['/trades', id]);
  }

  deleteTrade(): void {
    const t = this.trade();
    if (!t || this.deleting()) return;
    this.confirmService.confirm({
      message: `Delete this ${t.symbol} trade from "${t.accountName}", including notes and tags? This cannot be undone, and syncing won't bring it back to this account.`,
      header: 'Delete Trade',
      icon: 'pi pi-trash',
      acceptButtonStyleClass: 'p-button-danger',
      accept: () => {
        this.deleting.set(true);
        this.tradeService.deleteTrade(t.id).subscribe({
          next: () => {
            this.messageService.add({ severity: 'success', summary: 'Trade deleted', life: 3000 });
            this.router.navigate(['/trades']);
          },
          error: (err) => {
            this.deleting.set(false);
            const detail = err.error?.message ?? err.error ?? 'Could not delete trade.';
            this.messageService.add({ severity: 'error', summary: 'Delete failed', detail, life: 5000 });
          }
        });
      }
    });
  }

  formatPnL(value: number): string {
    const abs = Math.abs(value);
    return (value < 0 ? '-$' : '$') + abs.toFixed(2);
  }

  pnlClass(value: number): string {
    if (value > 0) return 'pnl-pos';
    if (value < 0) return 'pnl-neg';
    return 'pnl-zero';
  }

  navigatePrev(): void {
    const id = this.prevId();
    if (id != null) this.router.navigate(['/trades', id]);
  }

  navigateNext(): void {
    const id = this.nextId();
    if (id != null) this.router.navigate(['/trades', id]);
  }
}
