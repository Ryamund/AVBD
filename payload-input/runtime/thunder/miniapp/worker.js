"use strict";
const base = "http://127.0.0.1:18762/worker/";
const state = document.getElementById("state");
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let token = "";
let creating = null;
let watch = [];
const pending = new Map();
const stages = [];
const offsets = new Map();
const build = "film-removal-2";

function boundedRead(promise) {
    let timer;
    return Promise.race([promise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("host read timeout")), 3500);
    })]).finally(() => clearTimeout(timer));
}

async function request(route, body, key = token) {
    const headers = {"Content-Type": "application/json"};
    if (key) headers.Authorization = "Bearer " + key;
    const response = await fetch(base + route, {
        method: "POST", body: JSON.stringify(body), headers,
        signal: AbortSignal.timeout(5500), cache: "no-store", credentials: "omit"
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
}

function canonical(path) {
    return typeof path === "string" ? path.replaceAll("/", "\\").replace(/\\+$/, "").toLowerCase() : "";
}

function observation(job, detail, listed) {
    const request = detail?.meta?.req;
    const expected = job.infohash.toLowerCase();
    let hash;
    try { hash = new URL(request.url).searchParams.get("xt")?.toLowerCase(); } catch {}
    const matches = hash ? hash === "urn:btih:" + expected : request?.labels?.avbdBridgeId === job.id;
    if (!matches || detail?.protocol !== "bt" ||
        canonical(detail?.meta?.opts?.path) !== canonical(job.folder)) return null;
    return {
        id: job.id, hostId: String(detail.id), listed, identity: true, status: detail.status,
        downloaded: detail.progress?.downloaded, speed: detail.progress?.speed,
        files: (detail.status === "done" ? (detail.meta?.res?.files ?? []) : []).map(
            ({name, path, size, download, status}) => ({name, path, size, download, status})
        )
    };
}

async function snapshot(job, attemptId) {
    if (job.hostId) {
        try { return observation(job, await boundedRead(xunlei.tasks.detail({id: job.hostId})), false); }
        catch { return null; }
    }
    const candidate = attemptId || job.candidate;
    const offset = offsets.get(job.id) || 0;
    const list = await boundedRead(xunlei.tasks.list({offset, limit: 50, sort: "createdAtDesc"}));
    const ids = list.ids.map(String);
    offsets.set(job.id, ids.length === 50 && offset + 50 < list.total ? offset + 50 : 0);
    for (const id of candidate ? ids.filter(id => id === candidate) : ids) {
        const detail = await boundedRead(xunlei.tasks.detail({id})).catch(() => null);
        const item = observation(job, detail, true);
        if (item) { offsets.delete(job.id); return item; }
    }
    return null;
}

function publish(item) {
    if (item) pending.set(item.id, item);
}

async function dispatch(job) {
    creating = job.id;
    // An unresolved host promise retains its late result independently of later jobs.
    const release = () => { if (creating === job.id) creating = null; };
    const timer = setTimeout(release, 12000);
    stages.push({id: job.id, stage: "create_called"});
    try {
        let task;
        try { task = await xunlei.tasks.create({
            req: {url: job.magnet, labels: {avbdBridgeId: job.id}},
            opts: {path: job.folder}
        }); } catch (error) {
            stages.push({id: job.id, stage: "create_error", value: String(error?.code || "UNKNOWN")});
            publish({id:job.id, uncertain:true});
            return;
        }
        if (!task?.id) {
            stages.push({id:job.id, stage:"create_no_id"});
            publish({id:job.id, uncertain:true});
            return;
        }
        stages.push({id:job.id, stage:"create_returned", value:String(task.id)});
        for (let index = 0; index < 5; index++) {
            const item = await snapshot(job, String(task.id));
            if (item) { publish(item); return; }
            await sleep(650);
        }
        publish({id: job.id, uncertain: true});
    } catch {
        // Rejection from create may still follow a side effect in the host.
        publish({id: job.id, uncertain: true});
    } finally {
        clearTimeout(timer);
        release();
    }
}

async function observe() {
    for (;;) {
        const ordered = [...watch].sort((a,b) => Number(!!b.hostId) - Number(!!a.hostId));
        for (const job of ordered) {
            if (job.id === creating) continue;
            try { publish(await snapshot(job)); } catch { /* retry on the next observation */ }
        }
        await sleep(1500);
    }
}

async function queueIds() {
    const ids = new Set();
    let total;
    for (let offset = 0; ; offset += 50) {
        const page = await boundedRead(xunlei.tasks.list({offset, limit:50, sort:"createdAtAsc"}));
        if (!Array.isArray(page.ids) || !Number.isSafeInteger(page.total) ||
            (total !== undefined && page.total !== total)) throw Error("迅雷队列正在变化");
        total = page.total;
        for (const id of page.ids) ids.add(String(id));
        if (offset + page.ids.length >= total) break;
        if (page.ids.length !== 50) throw Error("迅雷队列分页不完整");
    }
    if (ids.size !== total) throw Error("迅雷队列尚未稳定");
    return ids;
}

async function removeFilmTask(command) {
    const {id, folder, hash, shared, nonce} = command;
    let outcome = "无法确认迅雷队列";
    try {
        if ((await queueIds()).has(id)) {
            const task = await boundedRead(xunlei.tasks.detail({id}));
            if (String(task.id) !== id || !folder || canonical(task.meta?.opts?.path) !== canonical(folder))
                throw Error("迅雷任务路径或 ID 不匹配");
            if (task.protocol === "bt") {
                const xt = new URL(task.meta.req.url).searchParams.get("xt");
                if (xt?.toLowerCase() !== "urn:btih:" + hash) throw Error("迅雷任务哈希不匹配");
            } else if (!command.name || task.name !== command.name) throw Error("迅雷原生任务身份不符");
            const members = task.meta?.res?.files;
            if (task.protocol === "bt" && !Array.isArray(members)) throw Error("尚无迅雷成员清单，保留任务");
            const media = (members || []).filter(f => f.download !== false && f.download !== 0 && /\.(mp4|mkv|mov|wmv|avi|ts|m2ts|webm|m4v)$/i.test(f.name));
            if (shared || media.length > 1) {
                if (!command.preserveOtherFiles || !Array.isArray(command.members))
                    throw Error("共享任务尚未明确保留其他成员文件");
                const signature = files => files.map(f => canonical(f.name) + "|" + String(f.size)).sort().join("\n");
                const selected = members.filter(f => f.download !== false && f.download !== 0);
                if (signature(selected) !== signature(command.members))
                    throw Error("共享任务成员清单与已核验清单不符，保留任务及文件");
            }
            const result = await boundedRead(xunlei.tasks.delete({id, deleteFiles:false}));
            if (String(result.id) !== id) throw Error("迅雷未确认指定 ID");
        }
        if ((await queueIds()).has(id)) throw Error("迅雷任务仍在队列");
        outcome = "absent";
    } catch (e) { outcome = String(e.message || "迅雷未确认移除").slice(0,120); }
    return {nonce, outcome};
}

async function connect() {
    let removalAck = null;
    for (;;) {
        if (token) {
            const observations = [...pending.values()];
            const batch = stages.slice(0,50);
            try {
                const reply = await request("cycle", {observations, build, busy: !!creating, stages:batch, removalAck});
                stages.splice(0,batch.length);
                for (const item of observations) {
                    if (pending.get(item.id) === item) pending.delete(item.id);
                }
                removalAck = reply.removal ? await removeFilmTask(reply.removal) : null;
                watch = reply.watch;
                if (reply.dispatch) void dispatch(reply.dispatch);
                state.textContent = ["桥接已连接。AVdb 的已提交表示投递结果，实际完成以此页校验记录为准。",
                    ...(reply.tasks || []).map(item => [
                        item.name + " · " + item.state,
                        "哈希 " + item.infohash,
                        "桥接任务 " + item.bridge_id + " · 迅雷 " + (item.xunlei_id || "待确认"),
                        "AVdb 下载记录 " + (item.avdb_task_ids || []).join(", "),
                        item.downloaded + " / " + item.total + " B · " + item.speed + " B/s",
                        "更新 " + (item.updated ? new Date(item.updated * 1000).toLocaleString() : "等待观测"),
                        item.save_path,
                        item.diagnostic || (item.completion ? "所有文件已校验，完成证明已保存。" : "尚待完成校验。")
                    ].join("\n"))].join("\n\n");
            } catch (error) {
                state.textContent = "桥接连接中断，正在重试。 " + error.message;
                if (error.message === "HTTP 401") {
                    token = "";
                    await xunlei.storage.remove("bridge.device.v1").catch(() => {});
                    state.textContent = "配对已失效，请重新获取本机配对码并在上方输入。";
                }
            }
        }
        await sleep(800);
    }
}

document.getElementById("pair").addEventListener("submit", async event => {
    event.preventDefault();
    const field = document.getElementById("code");
    const code = field.value.trim();
    field.value = "";
    if (typeof xunlei === "undefined" || !xunlei.tasks) {
        state.textContent = "请从 Windows 迅雷微应用打开。";
        return;
    }
    try {
        const reply = await request("pair", {code}, "");
        token = reply.token;
        try {
            await xunlei.storage.set("bridge.device.v1", token);
            state.textContent = "已记住本机配对，正在连接。";
        } catch {
            state.textContent = "本次已连接，迅雷私有存储不可用，下次打开需重新配对。";
        }
    } catch (error) {
        state.textContent = "配对失败。 " + error.message;
    }
});

async function restore() {
    if (typeof xunlei !== "undefined" && xunlei.storage) {
        try { token = await xunlei.storage.get("bridge.device.v1") || ""; }
        catch { state.textContent = "无法读取上次配对，请输入新的本机配对码。"; }
    }
    await connect();
}
void restore();
void observe();
