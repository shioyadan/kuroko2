import { type FigureMemory, validFigureMemory } from "./core/figure_match";
import { PdfScanner } from "./core/pdf_preview";
import { HistoryDatabase } from "./history_database";
import type { OverleafFile } from "./overleaf";
import { type OverleafSavedFigure, validPdfPath } from "./overleaf_history";

// The Git bridge uses the same limit for reading a PDF.
const MAX_PDF_BYTES = 50 * 1024 * 1024;
const database = new HistoryDatabase("kuroko.overleafIndex", "Overleaf PDF index");

export async function forgetProjectIndex(project: string): Promise<void> {
    await database.transaction("readwrite", store => store.delete(project));
}

// Only fingerprints and small thumbnails are cached, keyed by Git blob ID.
// The current project listing supplies the paths, including moves and copies.
export class ProjectPdfIndex {
    readonly pages = new Map<string, FigureMemory>();
    private loaded = false;

    constructor(readonly project: string) {}

    private async load(signal: AbortSignal): Promise<void> {
        if (this.loaded) return;
        try {
            const { result } = await database.transaction("readonly", store => store.get(this.project));
            if (result?.pages instanceof Map && !signal.aborted) {
                for (const [oid, page] of result.pages) {
                    if (page && validFigureMemory(page) && !page.fingerprint.shapes.length) this.pages.set(oid, page);
                }
            }
        } catch { /* Continue in memory if IndexedDB is blocked. */ }
        signal.throwIfAborted();
        this.loaded = true;
    }

    async scan(files: readonly OverleafFile[], history: readonly OverleafSavedFigure[], signal: AbortSignal,
        read: (file: OverleafFile) => Promise<Uint8Array<ArrayBuffer>>, progress: (done: number, total: number) => void): Promise<void> {
        await this.load(signal);
        const saved = new Map(history.filter(record => record.project === this.project).map(record => [record.path, record.oid]));
        const unique = new Map<string, OverleafFile>();
        for (const file of files) {
            if (validPdfPath(file.path) && saved.get(file.path) !== file.oid && file.size <= MAX_PDF_BYTES) {
                unique.set(file.oid, file);
            }
        }
        const previousSize = this.pages.size;
        for (const oid of this.pages.keys()) if (!unique.has(oid)) this.pages.delete(oid);
        const pending = [...unique.values()].filter(file => !this.pages.has(file.oid));
        if (!pending.length && previousSize === this.pages.size) return;

        const scanner = new PdfScanner();
        try {
            for (const [i, file] of pending.entries()) {
                signal.throwIfAborted();
                progress(i + 1, pending.length);
                try {
                    const bytes = await read(file);
                    signal.throwIfAborted();
                    const page = await scanner.describe(bytes, signal);
                    signal.throwIfAborted();
                    this.pages.set(file.oid, page);
                } catch {
                    signal.throwIfAborted();
                    // An unreadable PDF must not prevent other matches.
                    console.warn(`Could not compare Overleaf PDF: ${file.path}`);
                }
            }
        } finally { scanner.close(); }
        await database.transaction("readwrite", store => store.put({ id: this.project, pages: this.pages }));
    }
}
