import React, { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { formatResult } from "../format";

const ANCHOR_LABEL = { now: "从现在起算", old: "从原到期叠" };

function pad(n) { return String(n).padStart(2, "0"); }

function fmtLocal(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 与后端 add_seconds 同形：把 "YYYY-MM-DD HH:MM:SS" 当本地时间加秒 */
function addSec(ts, sec) {
  if (!ts) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/.exec(ts);
  if (!m) return "";
  const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]);
  d.setSeconds(d.getSeconds() + sec);
  return fmtLocal(d);
}

export default function Renew() {
  const [leases, setLeases] = useState([]);
  const [logs, setLogs] = useState([]);
  const [pol, setPol] = useState(null);
  const [anchor, setAnchor] = useState(null);
  const [lid, setLid] = useState(1);
  const [kind, setKind] = useState("T1");
  const [msg, setMsg] = useState("");
  const [dialMsg, setDialMsg] = useState("");
  const [busyDial, setBusyDial] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [confirmErr, setConfirmErr] = useState("");

  const load = async () => {
    const [ls, rs, p, a] = await Promise.all([
      api.leases(),
      api.renewals(),
      api.policy(),
      api.anchor(),
    ]);
    setLeases(ls);
    setLogs(rs);
    setPol(p);
    setAnchor(a);
  };
  useEffect(() => { load().catch((e) => setMsg("加载失败：" + e.message)); }, []);

  const selected = useMemo(() => leases.find((l) => l.id === lid) || null, [leases, lid]);
  const leaseSec = pol?.lease_sec ?? null;
  const mode = anchor?.档位 ?? "now";

  const flipAnchor = async (next) => {
    if (!next || next === mode || busyDial) return;
    setBusyDial(true);
    setDialMsg("");
    try {
      const a = await api.setAnchor(next);
      setAnchor(a);
      setDialMsg(`拨位已拨到「${a.档名}」（${a.档位}），后端已落账；本页后续续租与乙段租约都守这一档。`);
    } catch (e) {
      setDialMsg("拨位失败：" + e.message);
    } finally {
      setBusyDial(false);
    }
  };

  const openConfirm = () => {
    setConfirmErr("");
    setConfirmOpen(true);
  };
  const cancelConfirm = () => {
    if (submitting) return;
    setConfirmOpen(false);
    setConfirmErr("");
    setMsg(`已取消续租确认，未提交任何续租请求；租约 ${lid} 到期保持 ${selected?.expire_at ?? "—"}（exp-old 未动，锚点不产生半笔账）。`);
  };
  const submitRenew = async () => {
    setSubmitting(true);
    setConfirmErr("");
    try {
      const r = await api.renew({ 租约ID: lid, 种类: kind });
      setConfirmOpen(false);
      const lines = [
        formatResult(r),
        r.锚点 ? `锚点账：${r.锚点档名}（${r.锚点}）｜exp-old=${r["exp-old"]}｜提交时刻=${r["提交时刻"]}｜租约秒=${r["租约秒"]}｜新到期=${r["新到期"]}` : "",
      ].filter(Boolean);
      setMsg(lines.join("\n"));
      await load();
    } catch (e) {
      setConfirmErr("提交失败：" + e.message);
    } finally {
      setSubmitting(false);
    }
  };

  const projOld = selected && leaseSec != null ? addSec(selected.expire_at, leaseSec) : "";

  return (
    <div className="page">
      <h1>续租鼓</h1>
      <p className="lead">
        按 T1 / T2 / 提前 续租，两档种类同一套锚点规矩。续租锚点拨位只在本鼓：
        「从现在起算」让新到期贴提交时刻＋租约秒；「从原到期叠」让新到期贴 exp-old＋租约秒。
        脉钉板只提供租约秒，不决定锚点。
      </p>

      <div className="panel anchor-panel">
        <div className="anchor-head">
          <h2>续租锚点拨位</h2>
          <span className="anchor-persist">后端落账 · 整页重进仍在 · 甲/乙同一拨位</span>
        </div>
        <div className="anchor-dial" role="radiogroup" aria-label="续租锚点档">
          {[
            { key: "now", title: "从现在起算", formula: "新到期 = 提交时刻 + 租约秒",
              desc: "不把 exp-old 的剩余叠进来；提交早于 exp-old 时，新到期明显早于 exp-old+租约秒" },
            { key: "old", title: "从原到期叠", formula: "新到期 = exp-old + 租约秒",
              desc: "在原到期上再叠一档；不会收缩成提交时刻＋租约秒那个更早的点" },
          ].map((d) => (
            <button
              key={d.key}
              type="button"
              role="radio"
              aria-checked={mode === d.key}
              className={"dial-btn" + (mode === d.key ? " on" : "")}
              disabled={busyDial}
              onClick={() => flipAnchor(d.key)}
            >
              <span className="dial-title">{d.title}</span>
              <span className="dial-formula">{d.formula}</span>
              <span className="dial-desc">{d.desc}</span>
              <span className="dial-pin">{mode === d.key ? "● 当前档" : "○ 拨到这档"}</span>
            </button>
          ))}
        </div>
        <div className="anchor-readout" data-testid="anchor-readout">
          <span className="ro-label">锚点旁读（当前档）</span>
          <strong>{anchor ? `${anchor.档名}（${anchor.档位}）` : "读取中…"}</strong>
          <span className="ro-formula">{anchor?.公式}</span>
          {pol && <span className="ro-sec">脉钉板租约秒 = {pol.lease_sec}</span>}
        </div>
        {dialMsg && <div className="msg">{dialMsg}</div>}
      </div>

      <div className="panel">
        <div className="row">
          <label>租约ID
            <select value={lid} onChange={(e) => setLid(+e.target.value)}>
              {leases.map((l) => (
                <option key={l.id} value={l.id}>{l.id} · {l.ip} · {l.state} · 到期 {l.expire_at}</option>
              ))}
            </select>
          </label>
          <label>种类
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option>T1</option><option>T2</option><option>提前</option>
            </select>
          </label>
          <button onClick={openConfirm}>续租</button>
          <button className="secondary" onClick={load}>刷新</button>
        </div>
        {selected && (
          <div className="copy-strip" data-testid="copy-strip">
            <span>租约 ID：<b>{selected.id}</b></span>
            <span>客户端：<b>{selected.client_id}</b></span>
            <span>IP：<b>{selected.ip}</b></span>
            <span>exp-old（抄账）：<b>{selected.expire_at}</b></span>
            <span>脉钉板租约秒：<b>{leaseSec ?? "—"}</b></span>
            <span>当前锚点：<b>{ANCHOR_LABEL[mode] ?? mode}</b></span>
          </div>
        )}
        {msg && <div className="msg" data-testid="renew-msg">{msg}</div>}
      </div>

      <div className="panel">
        <table>
          <thead><tr><th>ID</th><th>租约</th><th>种类</th><th>锚点</th><th>结果</th><th>说明（exp-old / 提交 / 租约秒 / 新到期）</th><th>时间</th></tr></thead>
          <tbody>
            {logs.map((r) => (
              <tr key={r.id}>
                <td>{r.id}</td>
                <td>{r.lease_id}</td>
                <td>{r.kind}</td>
                <td>{r.anchor ? (ANCHOR_LABEL[r.anchor] || r.anchor) : "—"}</td>
                <td>{r.result}</td>
                <td className="detail-cell">{r.detail}</td>
                <td>{r.at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {confirmOpen && selected && (
        <div className="modal-mask" onClick={cancelConfirm}>
          <div className="modal" role="dialog" aria-modal="true" aria-label="续租确认" onClick={(e) => e.stopPropagation()}>
            <h2>续租确认</h2>
            <p className="modal-lead">确认前不提交。请核对五处抄账与本档锚点预期；点「确认提交续租」才真正写到期。</p>
            <div className="confirm-grid">
              <div><span>租约 ID</span><b>{selected.id}</b></div>
              <div><span>IP / 客户端</span><b>{selected.ip} · 客户端 {selected.client_id}</b></div>
              <div><span>种类</span><b>{kind}</b></div>
              <div><span>exp-old（原到期）</span><b>{selected.expire_at}</b></div>
              <div><span>脉钉板租约秒</span><b>{leaseSec ?? "—"} 秒</b></div>
              <div><span>当前锚点档</span><b className="anchor-hl">{ANCHOR_LABEL[mode] ?? mode}</b></div>
            </div>
            <div className="expect-box">
              {mode === "old" ? (
                <>
                  <div className="expect-title">本档预期（从原到期叠）</div>
                  <div>新到期必须贴近 <code>exp-old + {leaseSec}s</code> = <b>{projOld}</b></div>
                  <div className="expect-warn">不得收缩成「提交时刻 + {leaseSec}s」更早的点。</div>
                </>
              ) : (
                <>
                  <div className="expect-title">本档预期（从现在起算）</div>
                  <div>新到期必须贴近 <code>提交时刻 + {leaseSec}s</code>（提交时刻以确认后的服务端戳为准）</div>
                  <div>对照叠法 <code>exp-old + {leaseSec}s</code> = <b>{projOld}</b>；若此刻早于 exp-old，实际新到期应明显早于该点。</div>
                </>
              )}
            </div>
            {confirmErr && <div className="msg modal-err">{confirmErr}</div>}
            <div className="modal-actions">
              <button className="secondary" onClick={cancelConfirm} disabled={submitting}>取消（不提交）</button>
              <button onClick={submitRenew} disabled={submitting || leaseSec == null}>
                {submitting ? "提交中…" : "确认提交续租"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
