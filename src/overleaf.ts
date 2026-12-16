import { renderPdf } from "./core/pdf_preview";
import { downloadBlob } from "./file_access";
import type { FigureMemory } from "./core/figure_match";
import { forgetProjectIndex, ProjectPdfIndex } from "./overleaf_index";
import { canonicalProjectUrl, loadOverleafHistory, MAX_OVERLEAF_HISTORY, MAX_RECENT_PROJECTS,
    overleafDestinationSuggestions, projectDisplayName, putOverleafSavedFigure, readRecentProjects, validPdfPath, writeRecentProjects,
    type OverleafSavedFigure, type RecentOverleafProject } from "./overleaf_history";

export interface OverleafFile { readonly path: string; readonly oid: string; readonly size: number }
interface Project {
    api: "kuroko-overleaf-v2";
    url: string | null;
    files: OverleafFile[];
    folders?: string[];
    result?: "uploaded" | "unchanged";
}
export interface OverleafSnapshot {
    readonly available: boolean | null;
    readonly needsToken: boolean;
    readonly url: string | null;
    readonly files: readonly OverleafFile[];
    readonly folders: readonly string[];
    readonly recentProjects: readonly RecentOverleafProject[];
    readonly historyPersistent: boolean;
    readonly suggestions: readonly OverleafSavedFigure[];
    readonly scanProgress: string;
    readonly savedRevision: number;
    readonly lastSavedPath: string | null;
    readonly busy: boolean;
    readonly status: string;
    readonly error: string;
    readonly remote: { path: string; oid: string; bytes: Uint8Array<ArrayBuffer>; preview: string } | null;
    readonly confirmation: (Upload & { readonly expected: string }) | null;
}
type Upload = { readonly path: string; readonly pdf: Uint8Array<ArrayBuffer>; readonly preview: string | null; readonly memory: FigureMemory | null };
type Action =
    | { type: "PROBE" | "INIT" | "REFRESH" | "DISCONNECT" | "DOWNLOAD" | "CONFIRM_UPLOAD" | "DISMISS_CONFIRM" | "CANCEL" }
    | { type: "CONNECT"; url: string; token?: string }
    | { type: "FORGET_PROJECT"; url: string }
    | { type: "RENAME_PROJECT"; url: string; name: string }
    | { type: "SET_FIGURE"; memory: FigureMemory | null }
    | { type: "SELECT"; path: string }
    | ({ type: "PREPARE_UPLOAD" } & Omit<Upload, "memory">);

class BridgeError extends Error {
    constructor(message: string, readonly code: string) { super(message); }
}

// Kuroko stores only the launch key here. The browser manages saved passwords.
function launcherSession(): string {
    if (location.protocol !== "http:" || location.hostname !== "kuroko2.localhost") return "";
    const key = /^#kuroko=([a-f0-9]{64})$/.exec(location.hash)?.[1];
    if (key) history.replaceState(history.state, "", location.pathname + location.search);
    try {
        if (key) sessionStorage.setItem("kuroko.launcher", key);
        else return sessionStorage.getItem("kuroko.launcher") ?? "";
    } catch { /* Storage may be disabled. The current page still has the key. */ }
    return key ?? "";
}

export class OverleafStore {
    private state: OverleafSnapshot = {
        available: null, needsToken: false, url: null, files: [], folders: [], recentProjects: [], historyPersistent: true,
        suggestions: [], scanProgress: "", savedRevision: 0, lastSavedPath: null,
        busy: false, status: "", error: "", remote: null, confirmation: null
    };
    private session = launcherSession();
    private operation: { id: string; controller: AbortController; rendering: boolean } | null = null;
    private foreground = Promise.resolve();
    private indexRead: Promise<Uint8Array<ArrayBuffer>> | null = null;
    private index: ProjectPdfIndex | null = null;
    private scan: AbortController | null = null;
    private figure: FigureMemory | null = null;
    private history: readonly OverleafSavedFigure[] = [];
    private historyReady: Promise<void> | null = null;
    private probing: Promise<void> | null = null;
    private readonly listeners = new Set<() => void>();
    constructor(private readonly onSaved: (status: string) => void = () => {}) {}
    readonly getSnapshot = (): OverleafSnapshot => this.state;
    readonly subscribe = (listener: () => void): (() => void) => {
        this.listeners.add(listener);
        return () => { this.listeners.delete(listener); };
    };
    private publish(patch: Partial<OverleafSnapshot>): void {
        this.state = { ...this.state, ...patch };
        this.listeners.forEach(listener => listener());
    }
    private historyError(error: unknown): void {
        if (this.state.historyPersistent) console.warn(`Overleaf history is available for this session only: ${error instanceof Error ? error.message : String(error)}`);
        this.publish({ historyPersistent: false });
    }
    private updateSuggestions(): void {
        const project = canonicalProjectUrl(this.state.url);
        this.publish({ suggestions: overleafDestinationSuggestions(this.figure, project, this.history, this.state.files, this.index?.pages),
            lastSavedPath: this.history.find(record => record.project === project)?.path ?? null });
    }
    private stopScan(): void {
        this.scan?.abort();
        this.scan = null;
        if (this.state.scanProgress) this.publish({ scanProgress: "" });
    }
    private startScan(): void {
        if (!this.index || !this.figure || this.scan || this.state.busy || this.state.needsToken) return;
        this.scan = new AbortController();
        const { signal } = this.scan;
        void this.index.scan(this.state.files, this.history, signal, async file => {
            // Git accepts one operation at a time. Let user actions run between
            // reads, even while PDFium is rendering the previous page.
            while (this.operation) await this.foreground;
            signal.throwIfAborted();
            this.indexRead = this.readPdf(file);
            try { return await this.indexRead; }
            finally { this.indexRead = null; }
        }, (current, total) => this.publish({ scanProgress: `Comparing project PDFs… ${current} / ${total}` }))
            .catch(error => { if (!signal.aborted) console.warn("Could not cache Overleaf PDF comparisons.", error); })
            .finally(() => {
                if (signal.aborted) return;
                this.publish({ scanProgress: "" });
                this.updateSuggestions();
            });
    }
    private async readPdf(file: OverleafFile): Promise<Uint8Array<ArrayBuffer>> {
        const response = await this.request(`/pdf?${new URLSearchParams({ path: file.path, oid: file.oid })}`, {
            headers: { "X-Kuroko-Operation": this.operation?.id ?? crypto.randomUUID() }
        });
        return new Uint8Array(await response.arrayBuffer());
    }
    private ensureHistory(): Promise<void> {
        if (!this.historyReady) {
            try { this.publish({ recentProjects: readRecentProjects() }); } catch (error) { this.historyError(error); }
            this.historyReady = loadOverleafHistory().then(history => {
                this.history = history;
                this.updateSuggestions();
            }, error => this.historyError(error));
        }
        return this.historyReady;
    }
    private rememberProject(url: string): void {
        const project = canonicalProjectUrl(url);
        if (!project) return;
        const existing = this.state.recentProjects.find(value => value.url === project);
        const recentProjects = [existing ?? { url: project, name: "" }, ...this.state.recentProjects.filter(value => value.url !== project)].slice(0, MAX_RECENT_PROJECTS);
        this.saveRecentProjects(recentProjects);
    }
    private saveRecentProjects(recentProjects: readonly RecentOverleafProject[]): void {
        for (const { url } of this.state.recentProjects) {
            if (!recentProjects.some(item => item.url === url)) {
                void forgetProjectIndex(url).catch(error => console.warn("Could not remove the Overleaf PDF index.", error));
            }
        }
        this.publish({ recentProjects });
        try { writeRecentProjects(recentProjects); } catch (error) { this.historyError(error); }
    }
    private unavailable(): void {
        this.stopScan();
        this.index = null;
        this.publish({ available: false, needsToken: false, url: null, files: [], folders: [], remote: null,
            confirmation: null, suggestions: [], error: "", status: "" });
    }
    private probe(): Promise<void> {
        if (this.probing) return this.probing;
        if (!this.session) {
            this.unavailable();
            return Promise.resolve();
        }
        // This only reads local process state. Never clone/fetch a project on startup.
        this.probing = (async () => {
            try {
                this.project(await (await this.request("")).json(), true);
                await this.ensureHistory();
                this.startScan();
                if (this.state.url) this.rememberProject(this.state.url);
                this.publish({ status: this.state.needsToken ? "Reconnect to Overleaf to continue."
                    : this.state.url ? "Overleaf project connected." : "Choose an Overleaf project to continue." });
            } catch {
                this.unavailable();
            }
        })().finally(() => { this.probing = null; });
        return this.probing;
    }
    private project(value: Project, probing = false): void {
        if (value.api !== "kuroko-overleaf-v2" || !Array.isArray(value.files)) {
            throw new Error("Open the URL printed by ./kuroko2.sh to use Overleaf.");
        }
        const project = canonicalProjectUrl(value.url);
        const changedProject = canonicalProjectUrl(this.state.url) !== project;
        if (changedProject) {
            this.clearConfirmation();
            this.index = project ? new ProjectPdfIndex(project) : null;
        }
        // Opening the upload dialog rechecks the local snapshot. It should not
        // restart an in-progress scan when the project is unchanged.
        const files = this.state.files;
        if (!probing || changedProject || files.length !== value.files.length ||
            files.some((file, i) => file.path !== value.files[i].path || file.oid !== value.files[i].oid)) {
            this.stopScan();
        }
        const remote = this.state.remote;
        this.publish({ available: true, url: value.url, files: value.files, folders: value.folders ?? [],
            remote: !changedProject && remote && value.files.some(file => file.path === remote.path && file.oid === remote.oid) ? remote : null });
        this.updateSuggestions();
    }
    private async request(path: string, init: RequestInit = {}): Promise<Response> {
        const response = await fetch(`/api/overleaf${path}`, {
            ...init, credentials: "omit", cache: "no-store", mode: "same-origin", redirect: "error",
            headers: { "X-Kuroko-Session": this.session,
                ...(this.operation ? { "X-Kuroko-Operation": this.operation.id } : {}), ...init.headers }
        });
        if (!response.ok) {
            const value = await response.json().catch(() => null) as { error?: string; code?: string } | null;
            if (value?.code === "session") {
                this.session = "";
                try { sessionStorage.removeItem("kuroko.launcher"); } catch { /* Storage may be disabled. */ }
                this.unavailable();
            }
            throw new BridgeError(value?.error ?? "The local Overleaf server is unavailable. Run ./kuroko2.sh and reopen its URL.", value?.code ?? "unavailable");
        }
        return response;
    }
    private async json(path: string, body: object): Promise<Project> {
        return (await this.request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
    }
    private run(status: string, task: () => Promise<void>): void {
        if (this.operation) return;
        const operation = { id: crypto.randomUUID(), controller: new AbortController(), rendering: false };
        this.operation = operation;
        this.publish({ busy: true, error: "", status });
        console.info(status);
        const execute = async () => {
            if (this.indexRead) {
                await this.indexRead.catch(() => {});
                operation.controller.signal.throwIfAborted();
            }
            await task();
        };
        this.foreground = execute().catch(async error => {
            if (error instanceof BridgeError && error.code === "session") return;
            const cancelled = (error instanceof BridgeError && error.code === "cancelled") || (error instanceof DOMException && error.name === "AbortError");
            if (cancelled) {
                this.publish({ status: "Overleaf operation cancelled. Refresh before retrying an upload.", error: "" });
                console.info(this.state.status);
            } else {
                const message = error instanceof Error ? error.message : String(error);
                this.publish({ error: message, status: "Overleaf operation failed.",
                    needsToken: this.state.needsToken || (error instanceof BridgeError && error.code === "authentication") });
                if (this.state.needsToken) this.stopScan();
                console.error(`Overleaf: ${message}`);
            }
            // Refresh a connected project's snapshot after a possible conflict.
            // Chrome can mistake a successful GET after a failed login for a successful login.
            if (this.session && this.state.url && !this.state.needsToken) {
                try { this.project(await (await this.request("")).json()); } catch { /* Keep the useful original error. */ }
            }
        }).finally(() => {
            this.operation = null;
            this.publish({ busy: false });
            this.startScan();
        });
    }
    dispatch(action: Action): void {
        if (action.type === "SET_FIGURE") {
            this.figure = action.memory;
            this.clearConfirmation();
            this.updateSuggestions();
            this.startScan();
            return;
        }
        if (action.type === "PROBE") {
            // Opening a new launch URL in an existing tab may only change its fragment.
            if (location.hash.startsWith("#kuroko=")) this.session = launcherSession();
            else if (this.state.available !== null) return;
            void this.probe();
            return;
        }
        if (action.type === "CANCEL") {
            const operation = this.operation;
            if (!operation) return;
            operation.controller.abort();
            if (!this.indexRead && !operation.rendering) void this.json("/cancel", { operation: operation.id }).catch(error => {
                console.warn(`Could not cancel the Overleaf operation: ${error instanceof Error ? error.message : String(error)}`);
            });
            return;
        }
        if (action.type === "DISMISS_CONFIRM") { this.clearConfirmation(); return; }
        if (this.state.busy) return;
        switch (action.type) {
            case "INIT":
                this.clearConfirmation();
                this.run("Checking the local Overleaf server…", () => this.probe());
                break;
            case "FORGET_PROJECT": {
                const project = canonicalProjectUrl(action.url);
                this.saveRecentProjects(this.state.recentProjects.filter(value => value.url !== project));
                break;
            }
            case "RENAME_PROJECT": {
                const project = canonicalProjectUrl(action.url);
                this.saveRecentProjects(this.state.recentProjects.map(value => value.url === project
                    ? { ...value, name: projectDisplayName(action.name) } : value));
                break;
            }
            case "CONNECT": {
                const url = action.url.trim();
                if (!canonicalProjectUrl(url)) {
                    this.publish({ error: "Enter an Overleaf Git URL: https://git.overleaf.com/<project-id>. Do not include a token." });
                    break;
                }
                this.clearConfirmation();
                this.run("Connecting to Overleaf…", async () => {
                    this.project(await this.json("/connect", { url, token: action.token }));
                    if (this.state.url) this.rememberProject(this.state.url);
                    this.publish({ remote: null, needsToken: false, status: "Overleaf project connected." });
                    console.info("Overleaf project connected.");
                });
                break;
            }
            case "REFRESH":
                this.clearConfirmation();
                this.run("Refreshing Overleaf PDFs…", async () => {
                    this.project(await this.json("/refresh", {}));
                    this.publish({ status: "Overleaf PDF list refreshed." });
                });
                break;
            case "DISCONNECT":
                this.clearConfirmation();
                this.run("Disconnecting from Overleaf…", async () => {
                    this.project(await this.json("/disconnect", {}));
                    this.publish({ remote: null, status: "Overleaf disconnected." });
                });
                break;
            case "SELECT": {
                const file = this.state.files.find(file => file.path === action.path);
                if (!file) break;
                this.run("Opening Overleaf PDF…", async () => {
                    this.publish({ remote: null });
                    const bytes = await this.readPdf(file);
                    this.operation!.rendering = true;
                    this.publish({ status: "Rendering Overleaf PDF…" });
                    const preview = await renderPdf(bytes, this.operation!.controller.signal);
                    this.publish({ remote: { ...file, bytes, preview }, status: `Overleaf: ${file.path} · first page` });
                });
                break;
            }
            case "DOWNLOAD": {
                const remote = this.state.remote;
                if (remote) downloadBlob(new Blob([remote.bytes], { type: "application/pdf" }), remote.path.split("/").pop()!);
                break;
            }
            case "PREPARE_UPLOAD": {
                if (!this.state.url) break;
                const path = action.path.trim();
                if (!validPdfPath(path)) {
                    this.publish({ error: "Enter a relative PDF path, for example figures/figure.pdf." });
                    break;
                }
                const upload = { path, pdf: action.pdf, preview: action.preview, memory: this.figure };
                const previous = this.state.files.find(file => file.path === path);
                if (previous) {
                    this.publish({ confirmation: { ...upload, expected: previous.oid }, error: "" });
                    if (this.state.remote?.oid !== previous.oid || this.state.remote.path !== path) this.dispatch({ type: "SELECT", path });
                } else this.upload(upload, "");
                break;
            }
            case "CONFIRM_UPLOAD": {
                const confirmation = this.state.confirmation;
                if (confirmation) this.upload(confirmation, confirmation.expected);
                break;
            }
        }
    }
    private clearConfirmation(): void {
        if (this.state.confirmation) this.publish({ confirmation: null });
    }
    private upload(upload: Upload, expected: string): void {
        const projectUrl = this.state.url;
        if (!projectUrl) return;
        this.clearConfirmation();
        this.run("Uploading PDF to Overleaf…", async () => {
            const response = await this.request(`/upload?${new URLSearchParams({ path: upload.path, expected, project: projectUrl })}`, {
                method: "POST", headers: { "Content-Type": "application/pdf" }, body: upload.pdf
            });
            const project: Project = await response.json();
            this.project(project);
            const file = project.files.find(file => file.path === upload.path);
            if (!file || (project.result !== "uploaded" && project.result !== "unchanged")) throw new Error("The upload could not be confirmed. Refresh the project before trying again.");
            await this.rememberUpload(upload, projectUrl, file.oid);
            this.publish({ status: project.result === "unchanged" ? `Already up to date: ${upload.path}` : `Uploaded to Overleaf: ${upload.path}`,
                remote: upload.preview ? { ...file, bytes: upload.pdf, preview: upload.preview } : null,
                savedRevision: this.state.savedRevision + 1 });
            console.info(this.state.status);
            this.onSaved(this.state.status);
        });
    }
    private async rememberUpload(upload: Upload, url: string, oid: string): Promise<void> {
        const project = canonicalProjectUrl(url);
        if (!upload.memory || !project) return;
        await this.ensureHistory();
        const entry: OverleafSavedFigure = { ...upload.memory, id: `${project}\n${upload.path}`, project, path: upload.path, oid, savedAt: Date.now() };
        this.history = [entry, ...this.history.filter(record => record.project !== project || record.path !== upload.path)].slice(0, MAX_OVERLEAF_HISTORY);
        this.updateSuggestions();
        try { await putOverleafSavedFigure(entry); } catch (error) { this.historyError(error); }
    }
}
