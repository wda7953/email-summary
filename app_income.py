"""收入月報：學員 App 資料聚合純函式（零 I/O，方便測試）。

收款認列：月收入＝當月 Payments 每筆 total_amount 加總（單次＋套餐全額）。
paid_amount 欄不可靠（部分套餐記 0），一律用 total_amount。
"""


def parse_rows(raw):
    """raw: 含表頭的二維陣列（Google Sheets values）→ list[dict]，數字欄轉 int。"""
    if not raw:
        return []
    header = raw[0]
    out = []
    for r in raw[1:]:
        d = {header[i]: (r[i] if i < len(r) else "") for i in range(len(header))}
        # 金額/堂數容錯：Sheets 可能回傳格式化字串（千分位、小數），去逗號後用 float→int
        for k in ("total_amount", "period_sessions"):
            s = str(d.get(k, "")).replace(",", "").strip()
            try:
                d[k] = int(float(s))
            except (ValueError, TypeError):
                d[k] = 0
        out.append(d)
    return out


def rows_for_month(rows, venue, year, month):
    """篩出指定場地、指定年月（依 date 欄前綴 YYYY-MM）的列。"""
    ym = f"{year:04d}-{month:02d}"
    return [r for r in rows if r.get("venue") == venue and str(r.get("date", "")).startswith(ym)]


def _name(id2name, sid):
    return id2name.get(sid, f"?{sid[:8]}")


def roulie_price_split(rows, threshold=1000):
    """柔力收入依『單價＝總額÷堂數』分兩段：未滿門檻 vs 門檻(含)以上。
    含套餐（套餐單價＝總額÷堂數）；1000 本身歸「1000 以上」。
    回 below/above 金額、total、及四捨五入到小數一位的佔比。"""
    below = 0   # 單價 < threshold
    above = 0   # 單價 >= threshold（含門檻值本身）
    for r in rows:
        sess = r["period_sessions"] if r["period_sessions"] > 0 else 1  # 防除以零
        unit = r["total_amount"] / sess
        if unit < threshold:
            below += r["total_amount"]
        else:
            above += r["total_amount"]
    total = below + above
    return {
        "below": below,
        "above": above,
        "total": total,
        "below_pct": round(below / total * 100, 1) if total else 0.0,
        "above_pct": round(above / total * 100, 1) if total else 0.0,
    }


def summarize_roulie(rows, id2name):
    """柔力收入：單次(period_sessions==1)依姓名彙總，套餐(>1)逐筆列出。"""
    single_agg = {}  # (name, fee) -> [count, subtotal]
    package = []
    for r in rows:
        name = _name(id2name, r["student_id"])
        amt = r["total_amount"]
        if r["period_sessions"] == 1:
            fee = amt
            a = single_agg.setdefault((name, fee), [0, 0])
            a[0] += 1
            a[1] += amt
        else:
            package.append((name, amt, r["period_sessions"]))
    single = sorted(
        [(n, c, fee, sub) for (n, fee), (c, sub) in single_agg.items()],
        key=lambda x: -x[3],
    )
    single_total = sum(x[3] for x in single)
    package_total = sum(p[1] for p in package)
    return {
        "single": single,
        "package": sorted(package, key=lambda x: -x[1]),
        "single_total": single_total,
        "package_total": package_total,
        "total": single_total + package_total,
        "price_split": roulie_price_split(rows),  # 單價 1000 以下／以上 收入分段
    }


def summarize_wushi(rows, id2name, skip_names=frozenset()):
    """武士收款加總（排除 skip_names）後 ×60% 抽成。
    預設不排除任何人；黃誼淇是 60% 抽成、只是請款時間由 olan 決定，2026-09-16 起不再排除。
    保留 skip_names 參數機制，日後若有真正不抽成的學生可傳入。"""
    gross = 0
    for r in rows:
        if _name(id2name, r["student_id"]) in skip_names:
            continue
        gross += r["total_amount"]
    return {"gross": gross, "income": round(gross * 0.6)}


def count_sessions(rows, venue, year, month, id2name, skip_names=frozenset()):
    """Classes 出席堂數：指定場地/年月，預設不排除任何人。"""
    ym = f"{year:04d}-{month:02d}"
    n = 0
    for r in rows:
        if r.get("venue") != venue:
            continue
        if not str(r.get("date", "")).startswith(ym):
            continue
        if _name(id2name, r["student_id"]) in skip_names:
            continue
        n += 1
    return n


def sessions_by_week(rows, venue, year, month, id2name, weeks, skip_names=frozenset()):
    """逐週計 Classes 出席堂數（指定場地/年月），排除 skip_names。

    供武士業績報告跟行事曆對帳用。weeks 由呼叫端傳入 list[(ws, we)]（date 物件），
    與行事曆報告用同一套切週，確保逐週口徑一致。回傳 {(ws, we): 堂數}。
    """
    from datetime import date as _date
    out = {}
    for ws, we in weeks:
        n = 0
        for r in rows:
            if r.get("venue") != venue:
                continue
            ds = str(r.get("date", ""))[:10]
            try:
                d = _date.fromisoformat(ds)
            except ValueError:
                continue
            if not (ws <= d <= we):
                continue
            if _name(id2name, r.get("student_id", "")) in skip_names:
                continue
            n += 1
        out[(ws, we)] = n
    return out


def student_latest_unit_price(payments, venue):
    """每位學員在該場地的『代表單價』＝最近一筆有金額繳費的 總額÷堂數（App 成交價）。
    ⚠️ 不可假設套餐＝高單價：如 21000/30 堂＝700/堂。
    回 {student_id: unit_price(float)}；無該場地繳費者不列入（單價未知）。"""
    latest = {}  # sid -> (date, unit_price)
    for p in payments:
        if p.get("venue") != venue or p["total_amount"] <= 0:
            continue
        sess = p["period_sessions"] if p["period_sessions"] > 0 else 1  # 防除以零
        unit = p["total_amount"] / sess
        sid, d = p["student_id"], str(p.get("date", ""))
        if sid not in latest or d > latest[sid][0]:
            latest[sid] = (d, unit)
    return {sid: u for sid, (d, u) in latest.items()}


def student_price_tier(payments, venue, threshold=1000):
    """由 Payments 推每位學員在該場地的『代表單價』級距：below(<門檻)/above(>=門檻)。
    單價來源同 student_latest_unit_price。回 {student_id: 'below'|'above'}。"""
    return {sid: ("below" if u < threshold else "above")
            for sid, u in student_latest_unit_price(payments, venue).items()}


def payment_unit_prices(payments):
    """{payment_id: 單價}，單價＝該繳費包 總額÷堂數（0 元或無堂數不列入）。
    供武士「實際執行」用：每堂課依其 payment_id 連結的那個包定價，不猜最近繳費。"""
    out = {}
    for p in payments:
        pid = p.get("id", "")
        total = p["total_amount"]
        if not pid or total <= 0:
            continue
        sess = p["period_sessions"] if p["period_sessions"] > 0 else 1  # 防除以零
        out[pid] = total / sess
    return out


def summarize_wushi_executed(classes, payments, year, month, id2name,
                             skip_names=frozenset(), free_names=frozenset(),
                             perf_prices=None, not_in_app_names=frozenset()):
    """武士收入改『實際執行』認列（olan 2026-11-06 拍板，取代舊收款認列）：
    武士收入＝Σ(當月武士實際上課堂數 × 該堂單價) ×60%。
    - 單價＝該堂課 payment_id 連結的那個付款包 總額÷堂數（olan 2026-11-06 拍板：
      看每堂實際扣哪個包，不用「該生最近一筆繳費」猜——促銷包/一對二包才不會污染常態單價）。
    - skip_names：學員收入不計（排除黃誼淇、為舜的媽 林阿姨）→ 記 excluded，不進 gross。
    - free_names：免費課學員（如 x媽媽運動）→ 記 free，有付出工時算堂數但收入 $0，
      且不當「漏記價」提醒補價。優先於單價查找。
    - perf_prices：{student_id: 單價} 業績回報學員（堂費由老闆直接按堂數算進薪資、
      該堂無連結付款包）→ 用此對照表指定單價計入（仍 ×60%）。2026-11-06 加：吳彩足／邱玉青。
    - 其餘查無連結付款包的堂數 → 記 unknown 另報、不計入收入（補後認列）。
    - not_in_app_names：堂費不走「公司扣課 App」的人（小叔叔、吳彩足，olan 2026-12-02）→
      仍計入收入(counted)，但 app_counted 要扣掉；app_counted＝公司 App 實際扣課堂數。
    - ⚠️ 堂數顯示不在此排除：全部堂數用 count_sessions（不傳 skip）另算。
    回 {gross, income(×60%), counted, app_counted, free, unknown, excluded}。"""
    unit_by_pid = payment_unit_prices(payments)
    perf_prices = perf_prices or {}
    ym = f"{year:04d}-{month:02d}"
    gross = 0.0
    counted = app_counted = free = unknown = excluded = 0
    for c in classes:
        if c.get("venue") != "武士" or not str(c.get("date", "")).startswith(ym):
            continue
        sid = c.get("student_id", "")
        name = _name(id2name, sid)
        if name in skip_names:
            excluded += 1
            continue
        if name in free_names:
            free += 1
            continue
        u = unit_by_pid.get(c.get("payment_id", ""))   # 該堂連結的付款包單價
        if u is None:
            u = perf_prices.get(sid)                   # 業績回報學員改用指定單價
        if u is None:
            unknown += 1
            continue
        gross += u
        counted += 1
        if name not in not_in_app_names:
            app_counted += 1
    gross = round(gross)
    return {"gross": gross, "income": round(gross * 0.6),
            "counted": counted, "app_counted": app_counted,
            "free": free, "unknown": unknown, "excluded": excluded}


def count_sessions_by_price(classes, payments, venue, year, month, threshold=1000):
    """實際執行堂數依學員單價級距分段（1000 以下／以上，含套餐）。
    級距由 student_price_tier 決定；查不到該場地繳費的堂數計入 unknown 另報。
    佔比以『已分級堂數（below+above）』為分母，兩段相加＝100%。"""
    tier = student_price_tier(payments, venue, threshold)
    ym = f"{year:04d}-{month:02d}"
    below = above = unknown = 0
    for c in classes:
        if c.get("venue") != venue or not str(c.get("date", "")).startswith(ym):
            continue
        t = tier.get(c["student_id"])
        if t == "below":
            below += 1
        elif t == "above":
            above += 1
        else:
            unknown += 1
    counted = below + above
    return {
        "below": below, "above": above, "unknown": unknown,
        "total": below + above + unknown,
        "below_pct": round(below / counted * 100, 1) if counted else 0.0,
        "above_pct": round(above / counted * 100, 1) if counted else 0.0,
    }


def build_message(year, month, roulie, wushi, r_sessions, w_sessions, unresolved=0,
                  r_session_split=None):
    """組月報 LINE 訊息文字；回 (msg, warnings)。unresolved＝對不到學員名的收費筆數。"""
    warnings = []
    if roulie["total"] == 0 and wushi["gross"] == 0:
        warnings.append("柔力＋武士皆讀到 0，App 讀取可能失敗或該月無資料")
    if unresolved:
        warnings.append(f"{unresolved} 筆收費對不到學員名（顯示為 ?），收入歸屬／武士排除可能有誤")

    single_detail = "、".join(f"{n} {c}×{fee}" for n, c, fee, _ in roulie["single"])
    pkg_detail = "、".join(f"{n} {amt:,}" for n, amt, _ in roulie["package"])
    total = roulie["total"] + wushi["income"]

    # 柔力收入單價分段（1000 以下／以上，含套餐）；舊呼叫沒帶 price_split 就不顯示
    # 底部堂數列：新四層口徑武士已在武士段完整呈現，底部只列柔力不重複；
    # 舊「收款」口徑武士段無堂數，底部仍一併顯示武士。
    sessions_line = (f"柔力：{r_sessions} 堂" if wushi.get("counted") is not None
                     else f"柔力：{r_sessions} 堂　武士：{w_sessions} 堂")

    ps = roulie.get("price_split")
    split_lines = []
    if ps and ps["total"]:
        split_lines = [
            "單價分佈：",
            f"　1000以下 ${ps['below']:,}（{ps['below_pct']}%）",
            f"　1000以上 ${ps['above']:,}（{ps['above_pct']}%）",
        ]

    # 柔力實際執行堂數分段；舊呼叫沒帶就不顯示
    ss = r_session_split
    session_split_lines = []
    if ss and (ss["below"] + ss["above"]):
        line = (f"　柔力單價：1000以下 {ss['below']} 堂（{ss['below_pct']}%）"
                f"／1000以上 {ss['above']} 堂（{ss['above_pct']}%）")
        if ss.get("unknown"):
            line += f"；未分級 {ss['unknown']} 堂"
        session_split_lines = [line]

    # 武士段：有 counted＝新「實際執行」口徑；沒有＝舊「收款」口徑（相容舊呼叫/測試）
    # 四層口徑（olan 2026-12-02）：實際執行(工時,全部堂)／抽成堂數(計收入)／費用另計(排除)／
    # APP堂數(抽成扣掉不走公司扣課App的人)。免費課併進工時、不單列。
    if wushi.get("counted") is not None:
        wushi_lines = [
            "＝武士＝",
            f"實際執行（工作時數）：{w_sessions} 堂",
            f"抽成堂數：{wushi['counted']} 堂　${wushi['gross']:,} → 抽成 ${wushi['income']:,}（×60%）",
        ]
        if wushi.get("excluded"):
            wushi_lines.append(f"費用另計：{wushi['excluded']} 堂（黃誼淇／林阿姨，不計入收入）")
        if wushi.get("app_counted") is not None:
            wushi_lines.append(f"APP堂數：{wushi['app_counted']} 堂（抽成堂數扣小叔叔／吳彩足）")
        if wushi.get("unknown"):
            wushi_lines.append(f"　未計入 {wushi['unknown']} 堂（查無連結付款包，補後認列）")
    else:
        wushi_lines = [
            "＝武士＝",
            f"收款 ${wushi['gross']:,} → 抽成 ${wushi['income']:,}（×60%）",
        ]

    lines = [
        f"【{year}年{month}月 收入月報】",
        "",
        "＝柔力＝",
        f"單次：${roulie['single_total']:,}",
        f"　{single_detail}" if single_detail else "　（無）",
        f"套餐：${roulie['package_total']:,}",
        f"　{pkg_detail}" if pkg_detail else "　（無）",
        f"柔力小計：${roulie['total']:,}",
        *split_lines,
        "",
        *wushi_lines,
        "",
        "＝合計＝",
        f"本月收入：${total:,}",
        "",
        "＝堂數＝",
        sessions_line,
        *session_split_lines,
    ]
    msg = "\n".join(lines)
    if warnings:
        msg = "⚠️ 複查警告（請人工確認）\n" + "\n".join(f"・{w}" for w in warnings) + "\n\n" + msg
    return msg, warnings
