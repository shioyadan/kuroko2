/** A factory creates a disposable worker. A caller-supplied worker can handle sequential requests. */
export function workerRequest<T>(source: (() => Worker) | Worker, input: unknown, signal: AbortSignal,
    messages: { cancelled: string; timeout: string; failed: string }): Promise<T> {
    signal.throwIfAborted();
    return new Promise((resolve, reject) => {
        const worker = typeof source === "function" ? source() : source;
        const finish = () => {
            clearTimeout(timeout);
            signal.removeEventListener("abort", cancel);
            worker.onmessage = worker.onerror = null;
            if (typeof source === "function") worker.terminate();
        };
        const cancel = () => { finish(); reject(new DOMException(messages.cancelled, "AbortError")); };
        const timeout = setTimeout(() => { finish(); reject(new Error(messages.timeout)); }, 30000);
        signal.addEventListener("abort", cancel, { once: true });
        worker.onmessage = event => {
            finish();
            if (event.data.error) reject(new Error(event.data.error));
            else resolve(event.data);
        };
        worker.onerror = event => { finish(); reject(new Error(event.message || messages.failed)); };
        try { worker.postMessage(input); }
        catch (error) { finish(); reject(error); }
    });
}
