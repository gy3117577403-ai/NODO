import {describe, expect, test} from "@odoo/hoot";
import {saveCoatingVersion} from "@nodo_draw_cost/coating_version_save";
import {browser} from "@web/core/browser/browser";
import {patchWithCleanup} from "@web/../tests/web_test_helpers";

describe.current.tags("nodo");

function trackRequests() {
    const requests = [];
    patchWithCleanup(browser, {
        XMLHttpRequest: class extends EventTarget {
            open(method, url) { this.url = url; }
            setRequestHeader() {}
            send(body) {
                this.payload = JSON.parse(body).params;
                requests.push(this);
            }
            abort() { this.dispatchEvent(new Event("abort")); }
        },
    });
    return requests;
}

test("a canceled coating save rejects and retry keeps the same snapshot", async () => {
    const requests = trackRequests();
    const pending = saveCoatingVersion(8, 1, 49, "snapshot");
    expect(requests[0].url).toBe("/web/dataset/call_kw/nodo.draw.design/save_coating_version");
    requests[0].dispatchEvent(new Event("abort"));
    await expect(pending).rejects.toThrow(/已中断，请重试/);

    const retried = saveCoatingVersion(8, 1, 49, "snapshot");
    expect(requests[1].payload).toEqual(requests[0].payload);
    const saved = {id: 3, number: 1, total: 12.5};
    requests[1].response = JSON.stringify({result: saved});
    requests[1].dispatchEvent(new Event("load"));
    expect(await retried).toEqual(saved);
});

test("a coating save reports a bounded timeout and a network interruption", async () => {
    const requests = trackRequests();
    const waiting = saveCoatingVersion(8, 1, 49, "snapshot");
    expect(requests[0].timeout).toBe(15_000);
    requests[0].dispatchEvent(new Event("timeout"));
    await expect(waiting).rejects.toThrow(/等待保存结果超时，请重试/);

    const disconnected = saveCoatingVersion(8, 1, 49, "snapshot");
    requests[1].dispatchEvent(new Event("error"));
    await expect(disconnected).rejects.toThrow(/已中断，请重试/);
});
