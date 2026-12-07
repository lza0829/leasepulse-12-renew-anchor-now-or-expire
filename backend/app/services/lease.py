from __future__ import annotations

from app.db import db
from app.services.common import add_seconds, ip_from_pool, now, row, rows

# 续租锚点两档（规矩只归续租鼓的拨位）：
#   now —— 从提交时刻起算一档租约秒：新到期 = 提交时刻 + 租约秒
#   old —— 从原到期 exp-old 叠一档租约秒：新到期 = exp-old + 租约秒
ANCHOR_NOW = "now"
ANCHOR_OLD = "old"
ANCHOR_MODES = {
    ANCHOR_NOW: {"档位": ANCHOR_NOW, "档名": "从现在起算", "公式": "新到期 = 提交时刻 + 租约秒"},
    ANCHOR_OLD: {"档位": ANCHOR_OLD, "档名": "从原到期叠", "公式": "新到期 = exp-old + 租约秒"},
}
# 拨位入参的中文/别名归一
ANCHOR_ALIASES = {
    "now": ANCHOR_NOW,
    "从现在起算": ANCHOR_NOW,
    "从现在": ANCHOR_NOW,
    "提交时刻起算": ANCHOR_NOW,
    "提交起算": ANCHOR_NOW,
    "now-anchor": ANCHOR_NOW,
    "old": ANCHOR_OLD,
    "old-expire": ANCHOR_OLD,
    "从原到期叠": ANCHOR_OLD,
    "从原到期叠加": ANCHOR_OLD,
    "原到期叠": ANCHOR_OLD,
    "原到期": ANCHOR_OLD,
    "exp-old": ANCHOR_OLD,
    "expold": ANCHOR_OLD,
}
DEFAULT_ANCHOR = ANCHOR_NOW


def normalize_anchor(value: str | None) -> str:
    if value is None:
        return DEFAULT_ANCHOR
    key = str(value).strip().lower()
    if key in ANCHOR_ALIASES:
        return ANCHOR_ALIASES[key]
    if str(value).strip() in ANCHOR_ALIASES:
        return ANCHOR_ALIASES[str(value).strip()]
    raise ValueError(f"未知续租锚点档：{value}")


def anchor_view(mode: str) -> dict:
    m = ANCHOR_MODES[mode]
    return {**m, "可选": [ANCHOR_MODES[ANCHOR_NOW], ANCHOR_MODES[ANCHOR_OLD]]}


def _anchor_mode(conn) -> str:
    r = conn.execute("SELECT mode FROM renew_anchor WHERE id=1").fetchone()
    if r and r["mode"] in ANCHOR_MODES:
        return r["mode"]
    return DEFAULT_ANCHOR


def get_anchor() -> dict:
    with db() as conn:
        return anchor_view(_anchor_mode(conn))


def set_anchor(value: str) -> dict:
    mode = normalize_anchor(value)
    with db() as conn:
        conn.execute(
            "INSERT INTO renew_anchor(id, mode) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET mode=excluded.mode",
            (mode,),
        )
        log(conn, "锚点", f"续租锚点拨位→{ANCHOR_MODES[mode]['档名']}({mode})")
        return anchor_view(mode)


def log(conn, kind: str, detail: str) -> None:
    conn.execute("INSERT INTO events(kind, detail, at) VALUES (?,?,?)", (kind, detail, now()))


def policy(conn) -> dict:
    return row(conn.execute("SELECT * FROM policy WHERE id=1").fetchone())


def list_pools() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM pools ORDER BY id").fetchall())


def list_clients() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM clients ORDER BY id").fetchall())


def list_offers() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM offers ORDER BY id DESC").fetchall())


def list_leases() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM leases ORDER BY id DESC").fetchall())


def list_renewals() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM renewals ORDER BY id DESC").fetchall())


def list_naks() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM naks ORDER BY id DESC").fetchall())


def list_half() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM half_nego ORDER BY id DESC").fetchall())


def list_occupancy() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM occupancy ORDER BY ip").fetchall())


def list_events() -> list[dict]:
    with db() as conn:
        return rows(conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 80").fetchall())


def get_policy() -> dict:
    with db() as conn:
        return policy(conn)


def set_policy(fields: dict) -> dict:
    allowed = {"lease_sec", "t1_ratio", "t2_ratio", "early_renew", "sticky_ip", "conflict_probe", "stop_grant"}
    vals = {k: v for k, v in fields.items() if k in allowed}
    if not vals:
        raise ValueError("无有效字段")
    sets = ", ".join(f"{k}=?" for k in vals)
    with db() as conn:
        conn.execute(f"UPDATE policy SET {sets} WHERE id=1", tuple(vals.values()))
        log(conn, "脉钉", str(vals))
        return policy(conn)


def _used_hosts(conn, pool_id: int) -> set[int]:
    used = set()
    for r in conn.execute(
        "SELECT ip FROM leases WHERE pool_id=? AND state IN ('绑定','续租中','将到期')",
        (pool_id,),
    ):
        used.add(int(r["ip"].rsplit(".", 1)[-1]))
    for r in conn.execute(
        "SELECT ip FROM offers WHERE pool_id=? AND state='待确认'",
        (pool_id,),
    ):
        used.add(int(r["ip"].rsplit(".", 1)[-1]))
    return used


def _pick_ip(conn, pool: dict, client: dict) -> str | None:
    pol = policy(conn)
    used = _used_hosts(conn, pool["id"])
    if pol.get("sticky_ip") == "是":
        last = row(
            conn.execute(
                "SELECT ip FROM leases WHERE client_id=? AND pool_id=? ORDER BY id DESC LIMIT 1",
                (client["id"], pool["id"]),
            ).fetchone()
        )
        if last:
            host = int(last["ip"].rsplit(".", 1)[-1])
            if host not in used and pool["start_host"] <= host <= pool["end_host"]:
                return last["ip"]
    for host in range(pool["start_host"], pool["end_host"] + 1):
        if host not in used:
            return ip_from_pool(pool["network"], host)
    return None


def discover(client_id: int, xid: str) -> dict:
    with db() as conn:
        pol = policy(conn)
        if pol.get("stop_grant") == "是":
            conn.execute(
                "INSERT INTO naks(client_id, reason, at) VALUES (?,?,?)",
                (client_id, "止授中拒 Discover", now()),
            )
            log(conn, "拒授", f"client={client_id} 止授")
            return {"结果": "拒授", "说明": "止授中"}
        client = row(conn.execute("SELECT * FROM clients WHERE id=?", (client_id,)).fetchone())
        if not client:
            raise ValueError("无此客户端")
        pool_id = client["preferred_pool_id"] or 1
        pool = row(conn.execute("SELECT * FROM pools WHERE id=?", (pool_id,)).fetchone())
        ip = _pick_ip(conn, pool, client)
        if not ip:
            conn.execute(
                "INSERT INTO naks(client_id, reason, at) VALUES (?,?,?)",
                (client_id, "池耗尽", now()),
            )
            log(conn, "拒授", f"池耗尽 client={client_id}")
            return {"结果": "拒授", "说明": "池耗尽"}
        if pol.get("conflict_probe") == "是":
            # demo: host ending with 9 treated as conflict
            if ip.endswith(".9"):
                alt = _pick_ip(conn, pool, client)
                # mark .9 used fictively by inserting a phantom occupancy without lease
                conn.execute(
                    "INSERT OR REPLACE INTO occupancy(ip, lease_id, client_mac, state, at) VALUES (?,?,?,?,?)",
                    (ip, None, "冲突探测", "冲突", now()),
                )
                used = _used_hosts(conn, pool["id"])
                used.add(int(ip.rsplit(".", 1)[-1]))
                ip = None
                for host in range(pool["start_host"], pool["end_host"] + 1):
                    if host not in used:
                        ip = ip_from_pool(pool["network"], host)
                        break
                if not ip:
                    return {"结果": "拒授", "说明": "冲突后无空闲"}
        cur = conn.execute(
            "INSERT INTO offers(client_id, pool_id, ip, xid, state, at) VALUES (?,?,?,?,?,?)",
            (client_id, pool["id"], ip, xid, "待确认", now()),
        )
        oid = cur.lastrowid
        conn.execute(
            "INSERT INTO half_nego(client_id, offer_id, stage, state, at) VALUES (?,?,?,?,?)",
            (client_id, oid, "已Offer待Request", "进行中", now()),
        )
        log(conn, "索址", f"Discover→Offer {ip} xid={xid}")
        return {"结果": "完成", "OfferID": oid, "IP": ip, "XID": xid}


def request_ack(offer_id: int, requested_ip: str | None = None) -> dict:
    with db() as conn:
        pol = policy(conn)
        if pol.get("stop_grant") == "是":
            return {"结果": "拒授", "说明": "止授中"}
        off = row(conn.execute("SELECT * FROM offers WHERE id=?", (offer_id,)).fetchone())
        if not off or off["state"] != "待确认":
            raise ValueError("无有效 Offer")
        req_ip = requested_ip or off["ip"]
        if req_ip != off["ip"]:
            conn.execute(
                "INSERT INTO naks(client_id, reason, at) VALUES (?,?,?)",
                (off["client_id"], f"Request地址{req_ip}与Offer不符", now()),
            )
            conn.execute("UPDATE offers SET state='作废' WHERE id=?", (offer_id,))
            conn.execute(
                "UPDATE half_nego SET state='失败' WHERE offer_id=? AND state='进行中'",
                (offer_id,),
            )
            log(conn, "拒授", f"NAK offer={offer_id}")
            return {"结果": "拒授", "说明": "Request与Offer不符"}
        lease_sec = int(pol["lease_sec"])
        t1 = int(lease_sec * float(pol["t1_ratio"]))
        t2 = int(lease_sec * float(pol["t2_ratio"]))
        t0 = now()
        cur = conn.execute(
            """INSERT INTO leases(client_id, pool_id, ip, state, bound_at, t1_at, t2_at, expire_at, xid)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                off["client_id"],
                off["pool_id"],
                off["ip"],
                "绑定",
                t0,
                add_seconds(t0, t1),
                add_seconds(t0, t2),
                add_seconds(t0, lease_sec),
                off["xid"],
            ),
        )
        lid = cur.lastrowid
        client = row(conn.execute("SELECT * FROM clients WHERE id=?", (off["client_id"],)).fetchone())
        conn.execute(
            "INSERT OR REPLACE INTO occupancy(ip, lease_id, client_mac, state, at) VALUES (?,?,?,?,?)",
            (off["ip"], lid, client["mac"], "占用", t0),
        )
        conn.execute("UPDATE offers SET state='已Ack' WHERE id=?", (offer_id,))
        conn.execute(
            "UPDATE half_nego SET state='完成' WHERE offer_id=? AND state='进行中'",
            (offer_id,),
        )
        log(conn, "授址", f"Ack lease={lid} ip={off['ip']}")
        return {"结果": "完成", "租约ID": lid, "IP": off["ip"]}


def renew(lease_id: int, kind: str = "T1") -> dict:
    with db() as conn:
        pol = policy(conn)
        lease = row(conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone())
        if not lease or lease["state"] in ("已回收",):
            raise ValueError("无有效租约")
        if pol.get("early_renew") == "否" and kind == "提前":
            conn.execute(
                "INSERT INTO renewals(lease_id, kind, result, detail, at) VALUES (?,?,?,?,?)",
                (lease_id, kind, "拒绝", "禁止提前续租", now()),
            )
            log(conn, "续租", f"拒提前 lease={lease_id}")
            return {"结果": "拒绝", "说明": "禁止提前续租"}
        if pol.get("stop_grant") == "是" and lease["state"] == "绑定":
            # stop_grant blocks new grants; renew of bound still allowed unless we say otherwise
            pass
        lease_sec = int(pol["lease_sec"])
        t1 = int(lease_sec * float(pol["t1_ratio"]))
        t2 = int(lease_sec * float(pol["t2_ratio"]))
        # 一次续租只守一条锚点规矩：拨位在本事务内读取，全笔只用这一档
        mode = _anchor_mode(conn)
        mode_label = ANCHOR_MODES[mode]["档名"]
        t_submit = now()  # 提交时刻（服务端时钟，秒级取整）
        exp_old = lease["expire_at"]  # 抄账用：续租前授址簿上的原到期
        if mode == ANCHOR_OLD:
            # 从原到期叠一档：新到期 = exp-old + 租约秒（不收缩到提交时刻起算）
            new_expire = add_seconds(exp_old, lease_sec)
            anchor_base = exp_old
        else:
            # 从现在起算一档：新到期 = 提交时刻 + 租约秒（不把 exp-old 的剩余叠进来）
            new_expire = add_seconds(t_submit, lease_sec)
            anchor_base = t_submit
        conn.execute(
            "UPDATE leases SET state='续租中', bound_at=?, t1_at=?, t2_at=?, expire_at=? WHERE id=?",
            (t_submit, add_seconds(t_submit, t1), add_seconds(t_submit, t2), new_expire, lease_id),
        )
        conn.execute(
            "UPDATE leases SET state='绑定' WHERE id=?",
            (lease_id,),
        )
        detail = (
            f"锚点={mode_label}({mode})｜exp-old={exp_old}｜提交={t_submit}｜"
            f"租约秒={lease_sec}｜锚点基={anchor_base}｜新到期={new_expire}"
        )
        conn.execute(
            "INSERT INTO renewals(lease_id, kind, result, detail, at, anchor, expire_old, submit_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (lease_id, kind, "成功", detail, t_submit, mode, exp_old, t_submit),
        )
        # 占用映旁读同步：同 IP 租约续租后占用行刷新脉搏时间，IP/租约绑定不变
        client = row(conn.execute("SELECT mac FROM clients WHERE id=?", (lease["client_id"],)).fetchone())
        mac = client["mac"] if client else None
        conn.execute(
            "INSERT INTO occupancy(ip, lease_id, client_mac, state, at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(ip) DO UPDATE SET lease_id=excluded.lease_id, client_mac=excluded.client_mac, "
            "state='占用', at=excluded.at",
            (lease["ip"], lease_id, mac, "占用", t_submit),
        )
        log(
            conn,
            "续租",
            f"lease={lease_id} kind={kind} 锚点={mode} exp-old={exp_old} 提交={t_submit} "
            f"租约秒={lease_sec} 新到期={new_expire}",
        )
        return {
            "结果": "完成",
            "租约ID": lease_id,
            "种类": kind,
            "锚点": mode,
            "锚点档名": mode_label,
            "exp-old": exp_old,
            "提交时刻": t_submit,
            "租约秒": lease_sec,
            "锚点基": anchor_base,
            "到期": new_expire,
            "新到期": new_expire,
        }


def expire_reclaim(lease_id: int) -> dict:
    with db() as conn:
        lease = row(conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone())
        if not lease:
            raise ValueError("无此租约")
        conn.execute("UPDATE leases SET state='已回收' WHERE id=?", (lease_id,))
        conn.execute("DELETE FROM occupancy WHERE lease_id=?", (lease_id,))
        log(conn, "回收", f"lease={lease_id} ip={lease['ip']}")
        return {"结果": "完成", "IP": lease["ip"]}


def abandon_half(half_id: int) -> dict:
    with db() as conn:
        h = row(conn.execute("SELECT * FROM half_nego WHERE id=?", (half_id,)).fetchone())
        if not h or h["state"] != "进行中":
            raise ValueError("无进行中半协商")
        if h["offer_id"]:
            conn.execute("UPDATE offers SET state='作废' WHERE id=?", (h["offer_id"],))
        conn.execute("UPDATE half_nego SET state='已放弃' WHERE id=?", (half_id,))
        log(conn, "半协商", f"放弃 half={half_id}")
        return {"结果": "完成"}


def verify_snapshot() -> dict:
    with db() as conn:
        leases = rows(
            conn.execute(
                "SELECT id, ip, state, client_id FROM leases WHERE state IN ('绑定','续租中','将到期')"
            ).fetchall()
        )
        occ = rows(conn.execute("SELECT * FROM occupancy").fetchall())
        occ_ips = {o["ip"] for o in occ if o["state"] == "占用"}
        lease_ips = {l["ip"] for l in leases}
        return {
            "授址绑定数": len(leases),
            "占用数": len(occ_ips),
            "仅授址有": sorted(lease_ips - occ_ips),
            "仅占用有": sorted(occ_ips - lease_ips),
            "对齐": lease_ips == occ_ips,
        }
