#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IMDS MDS 报表机检工具
用法: python3 imds_check.py <MDS报表.pdf> [输出目录]
输出: <报表名>_检查清单.md + <报表名>_findings.json

检查依据: IMDS Recommendation 001 (2026-04)。
机检覆盖机械性规则; 分类对错、名实是否相符、物质是否选对等语义判断
不在机检范围, 须由审核人复核 (见清单末尾"机检盲区")。
"""
import sys, os, re, json, collections

try:
    import pymupdf
except ImportError:
    sys.exit("缺少依赖 PyMuPDF, 请先安装: pip install pymupdf")

CAS_RE = re.compile(r"^\s*(\d{2,7}-\d{2}-\d|system|-)\s*$")
CLASS_RE = re.compile(r"^\s*(\d\.\d+(?:\.\d+)?(?:\.[a-z])?|\d\.\d+\.[a-z])\s*$")
RANGE_RE = re.compile(r"^[\d.]+\s*-\s*[\d.]+$")
NUM_RE = re.compile(r"^[\d.]+$")
JOKER_NAMES = ("not to declare", "not declarable")
PSEUDO_OK = {  # IMDS 认可的无 CAS 通用物质, 只提示不判错
    "gf-fibre", "epoxy resin", "phenolic resin", "acrylic resin",
    "glass spheres", "glass fibre", "carbon fibre",
}

def extract(pdf_path):
    doc = pymupdf.open(pdf_path)
    lines = []
    for i, page in enumerate(doc):
        lines.append("===== PAGE %d =====" % (i + 1))
        lines.extend(page.get_text().splitlines())
    return lines, len(doc)

def build_recs(lines):
    recs, page = [], 0
    for i, ln in enumerate(lines):
        m = re.match(r"===== PAGE (\d+) =====", ln)
        if m:
            page = int(m.group(1))
        recs.append((i, page, ln))
    return recs

def parse_substances(recs):
    subs = []
    for idx, (li, pg, ln) in enumerate(recs):
        s = ln.strip()
        if not (CAS_RE.match(ln) and s):
            continue
        name_lines, level, j = [], None, idx - 1
        while j >= 0 and len(name_lines) < 4:
            t = recs[j][2].strip()
            if t == "":
                j -= 1; continue
            if re.fullmatch(r"[1-9]", t):
                level = int(t); break
            if "=====" in t or t in ("应用 [ID]", "EntServ Deutschland GmbH"):
                break
            name_lines.append(t); j -= 1
        foll, j = [], idx + 1
        while j < len(recs) and len(foll) < 16:
            t = recs[j][2].strip()
            if re.fullmatch(r"[1-9]", t) or "=====" in recs[j][2]:
                break
            if t:
                foll.append(t)
            j += 1
            if re.search(r"\[\d+\]\s*$", t) and len(foll) >= 2:
                break
        portion, rng = None, None
        if foll:
            try:
                portion = float(foll[0].replace(",", ""))
            except ValueError:
                portion = None
        if len(foll) > 1 and RANGE_RE.match(foll[1]):
            rng = foll[1]
        subs.append(dict(page=pg, level=level, name=" ".join(reversed(name_lines)),
                         cas=s, portion=portion, range=rng, foll=foll, line=li))
    return subs

def parse_materials(recs, subs):
    sub_by_line = {s["line"]: s for s in subs}
    events = []
    for i, (li, pg, ln) in enumerate(recs):
        s = ln.strip()
        if CLASS_RE.match(ln):
            nxt = [recs[k][2].strip() for k in range(i + 1, min(i + 6, len(recs))) if recs[k][2].strip()]
            if not any("回收" in t for t in nxt):
                continue
            weight, j = None, i - 1
            for k in range(i - 1, max(i - 15, 0), -1):
                t = recs[k][2].strip()
                if NUM_RE.fullmatch(t):
                    weight = float(t); break
                if t == "":
                    continue
            name_parts, level = [], None
            for k in range(i - 1, max(i - 20, 0), -1):
                t = recs[k][2].strip()
                if re.fullmatch(r"[1-9]", t):
                    level = int(t); break
                if t:
                    name_parts.append(t)
            parts = list(reversed(name_parts))
            while parts and (re.fullmatch(r"[\d.]+", parts[-1]) or re.fullmatch(r"\d+", parts[-1])
                             or re.match(r"^[A-Z]{2}\.", parts[-1]) or "/" == parts[-1]):
                parts.pop()
            events.append((i, "material", dict(page=pg, cls=s, weight=weight,
                          name=" / ".join(parts)[:110], level=level)))
        if i in sub_by_line:
            events.append((i, "substance", sub_by_line[i]))
    events.sort(key=lambda e: e[0])
    groups, cur = [], None
    for _, t, d in events:
        if t == "material":
            cur = dict(mat=d, subs=[], joker=0.0, total=0.0)
            groups.append(cur)
        elif cur is not None:
            cur["subs"].append(d)
            if d["portion"] is not None:
                cur["total"] += d["portion"]
                if d["cas"] == "system":
                    cur["joker"] += d["portion"]
    return groups

def parse_marking(recs):
    """零件标识'还没答复'的行数与就近节点名 (近似归属)。"""
    out = []
    for i, (li, pg, ln) in enumerate(recs):
        if ln.strip() != "还没答复":
            continue
        name_parts, level = [], None
        for k in range(i - 1, max(i - 25, 0), -1):
            t = recs[k][2].strip()
            if re.fullmatch(r"[1-9]", t):
                level = int(t); break
            if t and t not in ("还没答复",):
                name_parts.append(t)
        out.append(dict(page=pg, level=level,
                        name=" / ".join(reversed(name_parts))[:80]))
    return out

def range_limit(ll):
    return 3 if ll <= 7.5 else (5 if ll <= 20 else 10)

def tol_pct(w):
    if w is None: return None
    if w < 1: return 100.0
    if w < 100: return 10.0
    if w < 1000: return 5.0
    if w < 10000: return 2.0
    if w < 100000: return 1.0
    return 0.5

def main():
    pdf = sys.argv[1]
    outdir = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(os.path.abspath(pdf))
    os.makedirs(outdir, exist_ok=True)
    base = re.sub(r"\.pdf$", "", os.path.basename(pdf))
    lines, npages = extract(pdf)
    recs = build_recs(lines)
    subs = parse_substances(recs)
    groups = parse_materials(recs, subs)
    marking = parse_marking(recs)
    F = []  # findings: dict(sec, page, text, rule, grade)

    def add(sec, page, text, rule, grade):
        F.append(dict(sec=sec, page=page, text=text, rule=rule, grade=grade))

    # ---- J 野卡 ----
    for g in groups:
        m = g["mat"]
        if g["joker"] > 10.0001:
            add("J 野卡", m["page"], "材料「%s」(分类 %s) 野卡合计 %.2f%% 超过 10%%" % (m["name"], m["cls"], g["joker"]), "4.5.3.E", "A")
        elif g["joker"] >= 9.999:
            add("J 野卡", m["page"], "材料「%s」(分类 %s) 野卡合计正好 10%% 顶格" % (m["name"], m["cls"]), "4.5.3.E", "A")
        elif g["joker"] >= 5:
            add("J 野卡", m["page"], "材料「%s」(分类 %s) 野卡合计 %.2f%%" % (m["name"], m["cls"], g["joker"]), "4.5.3.E", "B")
    for s in subs:
        if s["cas"] == "system" and (s["portion"] or 0) >= 5:
            add("J 野卡", s["page"], "单个野卡「%s」占 %.2f%%" % (s["name"], s["portion"]), "4.5.3.E/B", "B")

    # ---- M 零件标识 ----
    for mk in marking:
        add("M 零件标识", mk["page"], "组件节点(层级 %s)「%s」零件标识未作答" % (mk["level"], mk["name"]), "4.2.3.A", "A")

    # ---- R 范围 ----
    for s in subs:
        if s["range"]:
            a, b = [float(v) for v in re.split(r"\s*-\s*", s["range"])]
            if b - a > range_limit(a) + 1e-9:
                add("R 范围", s["page"], "物质「%s」范围 %s 宽度 %.1f 超过上限 %d" % (s["name"][:60], s["range"], b - a, range_limit(a)), "4.5.4.B", "A")

    # ---- A 应用代码 / 管制物质 ----
    ni32 = [s for s in subs if "Nickel" in s["name"] and any("[32]" in f for f in s["foll"])]
    for s in ni32:
        add("A 应用代码", s["page"], "镍用应用代码 [32](经常触摸表面): 物质行「%s」占比 %s" % (s["name"], s["portion"]), "4.4.5.B", "A")
    pb_codes = collections.Counter()
    for s in subs:
        if s["cas"] in ("7439-92-1", "7440-43-9"):
            codes = [f for f in s["foll"] if re.search(r"\[\d+\]", f)]
            pb_codes[(s["cas"], codes[-1][-12:] if codes else "无代码")] += 1
            if not codes:
                add("A 应用代码", s["page"], "%s 无应用代码, 占比 %s" % (s["name"], s["portion"]), "4.4.5", "B")
    watch = ("Diboron", "Lead", "Cadmium", "Mercury", "chromate", "dichromate", "phthalate")
    for s in subs:
        foll_txt = " ".join(s["foll"])
        if any(w.lower() in s["name"].lower() for w in watch) and "SVHC" in foll_txt and not re.search(r"\[\d+\]", foll_txt):
            add("A 应用代码", s["page"], "SVHC/管制物质「%s」占比 %s, 未见应用代码" % (s["name"][:60], s["portion"]), "GADSL/SVHC", "B")

    # ---- P 伪物质 / 无 CAS (按名称聚合) ----
    pcand = {}
    for s_ in subs:
        p = s_["portion"] or 0
        key = None
        if "without declarable substances" in s_["name"] and p >= 20:
            key = ("伪物质", s_["name"])
        elif s_["cas"] == "-" and p >= 20 and s_["name"].strip().lower() not in PSEUDO_OK:
            key = ("无CAS", s_["name"])
        if key:
            pcand.setdefault(key, []).append((s_["page"], p))
    for (kind, nm), occ in sorted(pcand.items()):
        pages = sorted(set(pg for pg, _ in occ))
        mx = max(p for _, p in occ)
        add("P 伪物质", pages[0], "%s「%s」最高占 %.1f%%, 共 %d 处 (页: %s)" % (
            kind, nm[:60], mx, len(occ), ",".join(str(x) for x in pages[:8])), "4.5.1/客户口径", "B")

    # ---- N 命名 ----
    for g in groups:
        first = g["mat"]["name"].split(" / ")[0]
        if re.search(r"[A-Za-z]{2,}\d{2}\.\d{2}", first) or len(re.findall(r"\d+\.\d{2}", first)) >= 2:
            add("N 命名", g["mat"]["page"], "材料名疑似配方拼凑:「%s」" % g["mat"]["name"][:90], "4.4.2.B/D", "B")

    # ---- S 单物质材料 (带护栏, 按材料名聚合, 提示级) ----
    scand = {}
    for gi, g in enumerate(groups):
        ss = [x for x in g["subs"] if x["portion"] is not None]
        nxt = groups[gi + 1]["mat"]["level"] if gi + 1 < len(groups) else None
        cur_lv = g["mat"]["level"]
        if nxt is not None and cur_lv is not None and nxt > cur_lv:
            continue
        if g["total"] < 98.5 or not ss:
            continue
        main = max(ss, key=lambda x: x["portion"] or 0)
        if (main["portion"] or 0) < 99:
            continue
        if len(ss) == 1 or (len(ss) == 2 and any(x["cas"] == "system" for x in ss)):
            key = (g["mat"]["name"].split(" / ")[0][:50], main["name"][:40])
            scand.setdefault(key, []).append(g["mat"]["page"])
    ranked = sorted(scand.items(), key=lambda kv: -len(kv[1]))
    for (mn, sn), pages in ranked[:30]:
        add("S 单物质", pages[0], "材料「%s」近纯单物质(主物质「%s」≥99%%), 共 %d 处 (页: %s), 核对是否应引用标准材料" % (
            mn, sn, len(pages), ",".join(str(x) for x in sorted(set(pages))[:8])), "4.4.1.1.A", "B")
    if len(ranked) > 30:
        add("S 单物质", 0, "另有 %d 类低频近纯单物质材料未逐项列出" % (len(ranked) - 30), "4.4.1.1.A", "B")

    # ---- 抬头信息 ----
    head = "\n".join(lines[:60])
    mid = re.search(r"(\d{9,10}) / (\d+)", head)
    title = re.search(r"(Monitor|MDS|Report)", head)
    counts = collections.Counter(f["sec"] for f in F)
    md = []
    md.append("# IMDS 机检清单 — %s" % base)
    md.append("")
    md.append("- 文件: %s（%d 页）" % (os.path.basename(pdf), npages))
    if mid:
        md.append("- IMDS ID / 版本: %s / %s" % (mid.group(1), mid.group(2)))
    md.append("- 解析: 物质块 %d 个, 材料 %d 个, 零件标识未答 %d 处" % (len(subs), len(groups), len(marking)))
    md.append("- 回收料信息未答行数: %d（多为引用材料继承值, 仅供参考）" % sum(1 for _, _, ln in recs if ln.strip() == "回收还没答复"))
    md.append("- 铅/镉应用代码分布: %s" % dict(pb_codes))
    md.append("")
    md.append("## 计数总览")
    for sec in sorted(counts):
        md.append("- %s: %d 项" % (sec, counts[sec]))
    md.append("")
    md.append("## 逐项清单（A=坐实级, B=存疑/客户口径级; 均须人工复核后定性）")
    cur = None
    for f in sorted(F, key=lambda x: (x["sec"], x["page"])):
        if f["sec"] != cur:
            cur = f["sec"]
            md.append("")
            md.append("### %s（规则 %s）" % (cur, f["rule"]))
        md.append("- [p%d][%s] %s" % (f["page"], f["grade"], f["text"]))
    md.append("")
    md.append("## 机检盲区（脚本查不到, 须审核人处理）")
    md.append("- 材料分类与成分/功能是否相符、材料名是否名实相符、物质是否选对（如陶瓷中误用元素金属）——语义判断, 须逐项读树。")
    md.append("- 材料规范/标准号、标准材料号、5.1-5.3 类材料符号、回收料问答的自有/引用归属——不在 MDS 报表内, 须进 IMDS 系统核查。")
    md.append("- 螺丝/外壳等实物是否有镀层、喷涂而报表未建节点——须对实物与 BOM 核实。")
    md.append("- 委员会/标准材料（带 IMDS ID 的引用材料）内部的范围与成分, 接收方一般不判错, 机检未豁免, 复核时注意剔除。")
    md.append("- 客户专用拒收规则（各主机厂口径不同）须以客户评语原文为准逐条对号。")
    out_md = os.path.join(outdir, base + "_检查清单.md")
    out_json = os.path.join(outdir, base + "_findings.json")
    with open(out_md, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md) + "\n")
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump(F, fh, ensure_ascii=False, indent=1)
    print("OK ->", out_md)
    print("findings:", len(F), dict(counts))

if __name__ == "__main__":
    main()
