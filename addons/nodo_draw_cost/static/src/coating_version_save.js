import {browser} from "@web/core/browser/browser";
import {ConnectionAbortedError, ConnectionLostError, rpc} from "@web/core/network/rpc";
import {user} from "@web/core/user";

const SAVE_TIMEOUT_MS = 15_000;
const INTERRUPTED = "保存核算版本已中断，请重试。";
const TIMED_OUT = "等待保存结果超时，请重试。";

export async function saveCoatingVersion(designId, edit, geometryId, fingerprint) {
    const model = "nodo.draw.design";
    const method = "save_coating_version";
    const xhr = new browser.XMLHttpRequest();
    xhr.timeout = SAVE_TIMEOUT_MS;
    const request = rpc(`/web/dataset/call_kw/${model}/${method}`, {
        model, method, args: [[designId], edit, geometryId, fingerprint], kwargs: {context: user.context},
    }, {xhr, silent: true});

    let interruption;
    const stop = (event) => {
        if (interruption) return;
        interruption = event.type === "timeout" ? TIMED_OUT : INTERRUPTED;
        // The RPC helper settles aborts only through its own abort method.
        request.abort();
    };
    xhr.addEventListener("abort", stop);
    xhr.addEventListener("timeout", stop);
    try {
        return await request;
    } catch (error) {
        if (interruption) throw new Error(interruption);
        if (error instanceof ConnectionLostError || error instanceof ConnectionAbortedError) {
            throw new Error(INTERRUPTED);
        }
        throw error;
    } finally {
        xhr.removeEventListener("abort", stop);
        xhr.removeEventListener("timeout", stop);
    }
}
