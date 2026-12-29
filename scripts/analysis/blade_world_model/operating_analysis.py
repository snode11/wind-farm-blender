"""Compare operating modal clusters across sample rates, paired cases and wind seeds."""

from collections import Counter
from pathlib import Path

import numpy as np
from scipy import linalg, stats

if __package__:
    from . import bundle_runner as server, oma, operating_pilot as pilot
else:
    import bundle_runner as server
    import oma
    import operating_pilot as pilot


PRIMARY_HZ = 20
CHECK_HZ = (10, 40)
MODEL_ORDERS = tuple(range(4, 41, 2))
CLUSTER_RELATIVE_WIDTH = 0.03  # Within-record grouping only, not an acceptance limit.


def near_orders(members):
    return sorted({n for m in members for n in m["near_orders"]})


def cluster_modes(candidates, width=CLUSTER_RELATIVE_WIDTH):
    """Group from the lowest eligible pole and retain groups with a usable member."""
    groups = []
    eligible = (
        m for m in candidates
        if m["usable"] or m.get("reasons") == ["no_matching_fdd_peak"]
    )
    for m in sorted(eligible, key=lambda p: p["fn_hz"]):
        if not groups or m["fn_hz"] > groups[-1][0]["fn_hz"] * (1 + width):
            groups.append([])
        groups[-1].append(m)
    return [
        {
            "candidates": [m["candidate"] for m in group],
            "pole_count": len(group),
            "usable_pole_count": usable_count,
            "fn_hz": float(np.mean([m["fn_hz"] for m in group])),
            "zeta": float(np.mean([m["zeta"] for m in group])),
            "near_orders": near_orders(group),
        }
        for group in groups
        if (usable_count := sum(m["usable"] for m in group))
    ]


def analyse_setting(t, azimuth, y, labels, hz):
    result = oma.analyse(
        t, azimuth, y, labels, rows=32, orders=MODEL_ORDERS, decimation=pilot.FS // hz
    )
    for i, mode in enumerate(result["candidates"], 1):
        mode["candidate"] = i
    result["parameters"]["cluster_relative_width"] = CLUSTER_RELATIVE_WIDTH
    result["clusters"] = cluster_modes(result["candidates"])
    return result


def order_windows(t, rpm, frequency, orders, duration):
    """Half-open sample intervals where the measured rotor order is within 2/T of a pole."""
    windows = []
    for n in orders:
        near = abs(n * rpm / 60 - frequency) <= 2 / duration
        edges = np.flatnonzero(np.diff(near.astype(int), prepend=0, append=0))
        for start, stop in edges.reshape(-1, 2):
            windows.append(
                {
                    "n": n,
                    "start_s": float(t[start]),
                    "stop_s_exclusive": (
                        float(t[stop]) if stop < len(t) else float(t[0] + duration)
                    ),
                }
            )
    return windows


def analyse_record(root, manifest, rec, run, wind):
    saved = server.validate_record(root, manifest, rec, run, wind["bts_sha256"])
    cfg = manifest["configuration"]
    out = pilot.NativeOutput(root / "cases" / rec["id"] / server.OUTB)
    nodes = pilot.observation_nodes(out)
    native = pilot.displacement_names(nodes)
    for name, unit in [
        ("Azimuth", "(deg)"),
        ("RotSpeed", "(rpm)"),
        *((n, "(deg)") for n in pilot.ED_CHANNELS[2:]),
        *((n, "(m)") for n in native),
    ]:
        if out.units[out.index[name.replace("_", "")] + 1] != unit:
            raise ValueError(f"wrong native unit for {name}, expected {unit}")
    summary = pilot.check_record(out, cfg["duration_s"], cfg["transient_s"])
    gate = summary["window"]
    if (
        cfg["duration_s"] < cfg["transient_s"] + pilot.EFFECTIVE
        and gate["reason"] == "stationarity_gate_failed"
    ):
        gate["reason"] = "insufficient_effective_window"
    row = {
        "wind_bts_sha256": wind["bts_sha256"],
        "output": saved["output"],
        "window": gate,
        "wall_s": saved["wall_s"],
        "cpu_s": saved["cpu_s"],
        "oma": None,
        "oma_checks": {},
        "range_min_mean_max": summary["range_min_mean_max"],
    }
    if "effective_minute_means" in summary:
        row["effective_minute_means"] = summary["effective_minute_means"]
    if not gate["usable"]:
        row["status"] = (
            "insufficient_effective_window"
            if gate["reason"] == "startup_only"
            else gate["reason"]
        )
        return row
    sl = slice(gate["start_sample"], gate["stop_sample_exclusive"])
    t, rpm = out.time[sl], out.read(["RotSpeed"])[sl, 0]
    tip = len(cfg["span_fraction_by_one_based_node"])
    labels = pilot.displacement_names((f"{(tip + 1) // 2:03d}", f"{tip:03d}"))
    azimuth, y = out.read(["Azimuth"])[sl, 0], out.read(native)[sl]
    settings = {}
    for hz in (PRIMARY_HZ, *CHECK_HZ):
        result = analyse_setting(t, azimuth, y, labels, hz)
        result["native_displacement_channels"] = dict(zip(labels, native))
        oma.add_wind_spectrum(result, out, sl)
        result["rpm_min_mean_max"] = [
            float(v) for v in (rpm.min(), rpm.mean(), rpm.max())
        ]
        for mode in result["candidates"]:
            if mode["fn_hz"] is not None:
                mode["rpm_order_windows"] = order_windows(
                    t, rpm, mode["fn_hz"],
                    result["parameters"]["harmonics"], pilot.EFFECTIVE,
                )
        settings[hz] = result
    primary = settings[PRIMARY_HZ]
    row["oma"] = primary
    row["oma_checks"] = {str(hz): settings[hz] for hz in CHECK_HZ}
    row["setting_differences"] = {
        str(hz): setting_differences(primary, settings[hz]) for hz in CHECK_HZ
    }
    row["status"] = "analysed" if primary["clusters"] else "no_usable_modes"
    return row


def cluster_shapes(result):
    """Attach an orthonormal basis for matching, without serializing complex arrays."""
    if not result:
        return []
    modes = {m["candidate"]: m for m in result["candidates"]}
    clusters = result.get("clusters")
    if clusters is None:
        clusters = cluster_modes(modes.values())
    shaped = []
    for group in clusters:
        vectors = [
            modes[i]["ssi_shape"]["components_re_im"] for i in group["candidates"]
        ]
        matrix = np.array(
            [[complex(*v[k]) for v in vectors] for k in sorted(vectors[0])]
        )
        shaped.append(dict(group, basis=linalg.orth(matrix)))
    return shaped


def correspond(reference, candidates):
    """Mean squared projection of the smaller subspace, equal to MAC for singletons."""
    if not reference or not candidates:
        return []
    similarity = np.empty((len(reference), len(candidates)))
    for i, ref in enumerate(reference):
        for j, other in enumerate(candidates):
            overlap = ref["basis"].conj().T @ other["basis"]
            similarity[i, j] = min(1.0, np.sum(abs(overlap) ** 2) / min(overlap.shape))
    return oma.match_frequencies([m["fn_hz"] for m in reference], candidates, similarity)


def setting_differences(primary, check):
    """Signed differences of cluster means, with no cross-setting acceptance rule."""
    a, b = cluster_shapes(primary), cluster_shapes(check)
    by_primary = {i: j for i, j, _ in correspond(a, b)}
    differences = []
    for i, ref in enumerate(a):
        other = b[by_primary[i]] if i in by_primary else None
        delta = other["fn_hz"] - ref["fn_hz"] if other else None
        differences.append(
            {
                "primary_candidates": ref["candidates"],
                "check_candidates": other["candidates"] if other else [],
                "primary_fn_hz": ref["fn_hz"],
                "check_fn_hz": other["fn_hz"] if other else None,
                "difference_hz": delta,
                "difference_percent": 100 * delta / ref["fn_hz"] if other else None,
                "near_orders": near_orders([ref, other]) if other else ref["near_orders"],
            }
        )
    return differences


def compare(healthy, case):
    pair = {
        "healthy_id": healthy["id"],
        "case_id": case["id"],
        "case": case["case"],
        "seed": case["seed"],
        "healthy_status": healthy["status"],
        "case_status": case["status"],
        "matches": [],
        "unmatched_healthy": [],
        "unmatched_case": [],
    }
    a, b = cluster_shapes(healthy.get("oma")), cluster_shapes(case.get("oma"))
    matches = []
    if a and b:
        if healthy["wind_bts_sha256"] != case["wind_bts_sha256"]:
            pair["status"] = "wind_mismatch"
        else:
            matches = correspond(a, b)
            pair["status"] = "unmatched"
    else:
        pair["status"] = "healthy_unavailable" if not a else "case_unavailable"
    for i, j, similarity in matches:
        ref, other = a[i], b[j]
        equal = ref["pole_count"] == other["pole_count"]
        delta = other["fn_hz"] - ref["fn_hz"] if equal else None
        pair["matches"].append(
            {
                "healthy_candidates": ref["candidates"],
                "case_candidates": other["candidates"],
                "healthy_pole_count": ref["pole_count"],
                "case_pole_count": other["pole_count"],
                "healthy_candidate": (
                    ref["candidates"][0] if ref["pole_count"] == 1 else None
                ),
                "case_candidate": (
                    other["candidates"][0] if other["pole_count"] == 1 else None
                ),
                "healthy_fn_hz": ref["fn_hz"],
                "case_fn_hz": other["fn_hz"],
                "delta_fn_hz": delta,
                "delta_sum_fn_hz": delta * ref["pole_count"] if equal else None,
                "delta_fn_percent": 100 * delta / ref["fn_hz"] if equal else None,
                "reason": None if equal else "pole_count_mismatch",
                "near_orders": near_orders([ref, other]),
                "healthy_zeta": ref["zeta"],
                "case_zeta": other["zeta"],
                "delta_zeta": other["zeta"] - ref["zeta"],
                "mac": similarity,
            }
        )
    pair["unmatched_healthy"] = [
        m["candidates"] for i, m in enumerate(a) if i not in {x[0] for x in matches}
    ]
    pair["unmatched_case"] = [
        m["candidates"] for j, m in enumerate(b) if j not in {x[1] for x in matches}
    ]
    if matches:
        pair["status"] = (
            "partial"
            if pair["unmatched_healthy"]
            or pair["unmatched_case"]
            or any(m["reason"] for m in pair["matches"])
            else "matched"
        )
    return pair


def healthy_spread(healthy):
    """Each selected healthy seed contributes at most one mean per matched cluster."""
    healthy = list(healthy)
    references, groups = [], []
    for row in healthy:
        candidates = cluster_shapes(row.get("oma"))
        matched = correspond(references, candidates)
        group_for = {j: (i, similarity) for i, j, similarity in matched}
        for j, mode in enumerate(candidates):
            if j in group_for:
                i, similarity = group_for[j]
            else:
                i, similarity = len(groups), None
                references.append(mode)
                groups.append([])
            groups[i].append(
                {
                    "seed": row["seed"],
                    "candidates": mode["candidates"],
                    "pole_count": mode["pole_count"],
                    "near_orders": mode["near_orders"],
                    "fn_hz": mode["fn_hz"],
                    "zeta": mode["zeta"],
                    "mac_to_reference": similarity,
                }
            )
    spread = []
    for members in groups:
        f = np.array([m["fn_hz"] for m in members])
        mean, zeta = float(f.mean()), float(np.mean([m["zeta"] for m in members]))
        sd = float(f.std(ddof=1)) if len(f) >= 2 else None
        relative = sd / mean if sd is not None else None
        c = interval = None
        if sd is not None:
            c = float(relative / oma.relative_sd_c1(mean, zeta, pilot.EFFECTIVE))
            dof = len(f) - 1
            interval = (c * np.sqrt(dof / stats.chi2.ppf([0.975, 0.025], dof))).tolist()
        spread.append(
            {
                "members": members,
                "n": len(members),
                "expected_seeds": len(healthy),
                "missing_seeds": [
                    r["seed"]
                    for r in healthy
                    if r["seed"] not in {m["seed"] for m in members}
                ],
                "mean_fn_hz": mean,
                "mean_zeta": zeta,
                "sd_hz": sd,
                "relative_sd": relative,
                "near_orders": near_orders(members),
                "c": c,
                "c_95": interval,
                "status": (
                    "estimated"
                    if sd is not None and len(members) == len(healthy)
                    else "insufficient_seeds"
                ),
            }
        )
    return spread


STATUS = {
    "selected": "已选定",
    "incomplete_healthy_records": "健康记录不全",
    "insufficient_qualified_seeds": "合格种子不足三个",
    "inactive": "未启用",
    "pending_seed_selection": "待选种子",
    "analysed": "已分析",
    "no_usable_modes": "无可用模态",
    "missing_record": "未返回",
    "invalid_record": "记录校验或分析失败",
    "insufficient_effective_window": "不足 600 s 有效窗",
    "stationarity_gate_failed": "稳态门槛未通过",
    "healthy_unavailable": "健康参考不可用",
    "case_unavailable": "扰动记录不可用",
    "unmatched": "模态未配对",
    "partial": "部分配对",
    "matched": "已配对",
    "wind_mismatch": "风盒不一致",
    "estimated": "种子齐全",
    "insufficient_seeds": "种子不足",
}


def order_text(group):
    return "、".join(f"{n}P" for n in group["near_orders"]) or "—"


def markdown(result):
    rows = result["records"]
    counts = Counter(r["status"] for r in rows)
    selection = result["seed_selection"]
    source = "命令行给定" if selection["source"] == "command_line" else "按稳态门槛选取"
    state = STATUS[selection["status"]]

    def seed_list(key):
        return "、".join(map(str, selection[key])) or "无"

    lines = [
        "# 运行模态分析",
        "",
        f"**{state}**（{source}）",
        "",
        f"- 登记种子为 {seed_list('registered_seeds')}",
        f"- 合格种子为 {seed_list('passed_gate')}",
        f"- 选定种子为 {seed_list('selected_seeds')}",
        "",
        f"{len(rows)} 条计划记录，输出范围 `{result['outputs']}`。"
        + "，".join(f"{STATUS[k]} {v} 条" for k, v in counts.items())
        + "。",
        "",
        "| 风种子 | 算例 | 记录状态 | 主设置可用极点数 |",
        "|---|---|---|---:|",
    ]
    for r in rows:
        n = sum(g["usable_pole_count"] for g in r["oma"]["clusters"]) if r.get("oma") else "—"
        lines.append(f"| {r['seed']} | {r['case']} | {STATUS[r['status']]} | {n} |")
    if any(r.get("oma") for r in rows):
        lines += [
            "",
            "## 各设置的可用模态簇",
            "",
            "20 Hz 为主设置，10 Hz 用于复核，二阶摆振用 40 Hz 复核。"
            "差值为复核簇均频减主簇均频，百分比以主簇均频为分母。"
            "候选编号在各设置内独立，未配对的差值留空。",
            "",
            "| 种子／算例 | 设置 Hz | 候选编号 | 可用极点数／总数 | 簇均频 Hz | near_orders | 主簇候选编号 | 差值 mHz | 差值 % |",
            "|---|---:|---|---:|---:|---|---|---:|---:|",
        ]
        rejected = []
        for r in rows:
            if not r.get("oma"):
                continue
            for hz, run in [(str(PRIMARY_HZ), r["oma"]), *r["oma_checks"].items()]:
                modes = {m["candidate"]: m for m in run["candidates"]}
                clustered = set()
                differences = {
                    tuple(d["check_candidates"]): d
                    for d in r["setting_differences"].get(hz, [])
                    if d["check_candidates"]
                }
                for group in run["clusters"]:
                    ids = group["candidates"]
                    clustered.update(ids)
                    labels = "、".join(
                        str(i) if modes[i]["usable"] else f"{i}（仅缺 FDD 峰）"
                        for i in ids
                    )
                    diff = differences.get(tuple(ids))
                    primary = (
                        "、".join(map(str, diff["primary_candidates"])) if diff else "—"
                    )
                    delta = f"{1000*diff['difference_hz']:+.3f}" if diff else "—"
                    pct = f"{diff['difference_percent']:+.3f}" if diff else "—"
                    lines.append(
                        f"| {r['seed']}／{r['case']} | {hz} | {labels} | "
                        f"{group['usable_pole_count']}／{group['pole_count']} | "
                        f"{group['fn_hz']:.6f} | {order_text(group)} | {primary} | {delta} | {pct} |"
                    )
                near = [
                    f"#{m['candidate']} ({order_text(m)})"
                    for m in run["candidates"]
                    if m["candidate"] not in clustered and m["near_orders"]
                ]
                if near:
                    rejected.append(f"| {r['seed']}／{r['case']} | {hz} | {', '.join(near)} |")
        if rejected:
            lines += [
                "",
                "### 接近谐波但未入簇的候选",
                "",
                "| 种子／算例 | 设置 Hz | 候选编号 (near_orders) |",
                "|---|---:|---|",
                *rejected,
            ]
    lines += ["", "## 同风健康配对", ""]
    pairs = result["pairs"]
    if pairs:
        summary = "，".join(
            f"{STATUS[k]} {v} 组"
            for k, v in Counter(p["status"] for p in pairs).items()
        )
        lines.append(summary + "。")
    elif selection["status"] != "selected":
        lines.append(f"{state}，不进行同风配对。")
    else:
        lines.append("没有选定种子的扰动算例。")
    if any(p["matches"] for p in pairs):
        lines += [
            "",
            "| 种子／算例 | 健康簇均频 Hz | 极点数 健康／扰动 | 平均频移 mHz | 频移之和 mHz | 平均频移 % | near_orders | 说明 | 平均阻尼比 健康／扰动 | 振型相似度 |",
            "|---|---:|---|---:|---:|---:|---|---|---|---:|",
        ]
        for p in pairs:
            for m in p["matches"]:
                shift = total = percent = "—"
                reason = "极点数不同" if m["reason"] == "pole_count_mismatch" else ""
                if m["delta_fn_hz"] is not None:
                    shift = f"{m['delta_fn_hz']*1000:+.3f}"
                    total = f"{m['delta_sum_fn_hz']*1000:+.3f}"
                    percent = f"{m['delta_fn_percent']:+.3f}"
                lines.append(
                    f"| {p['seed']}／{p['case']} | {m['healthy_fn_hz']:.6f} | "
                    f"{m['healthy_pole_count']}／{m['case_pole_count']} | {shift} | "
                    f"{total} | {percent} | {order_text(m)} | {reason} | "
                    f"{m['healthy_zeta']:.5f}／{m['case_zeta']:.5f} | {m['mac']:.4f} |"
                )
    lines += ["", "## 健康频率散布与运行误差常数", ""]
    if result["healthy_spread"]:
        lines += [
            "| 簇均频 Hz | 健康种子数 | 样本标准差 mHz | c | c 的 95% 卡方区间 | near_orders | 状态 |",
            "|---:|---:|---:|---:|---|---|---|",
        ]
        for group in result["healthy_spread"]:
            sd = "—" if group["sd_hz"] is None else f"{1000*group['sd_hz']:.3f}"
            c = "—" if group["c"] is None else f"{group['c']:.3f}"
            bounds = group["c_95"]
            interval = f"[{bounds[0]:.3f}, {bounds[1]:.3f}]" if bounds else "—"
            lines.append(
                f"| {group['mean_fn_hz']:.6f} | {group['n']}/{group['expected_seeds']} | "
                f"{sd} | {c} | {interval} | {order_text(group)} | {STATUS[group['status']]} |"
            )
    elif selection["status"] != "selected":
        lines.append(f"{state}，不计算跨种子散布。")
    else:
        lines.append("没有可用于跨种子比较的健康模态。")
    nw = sum(
        len(m.get("rpm_order_windows", []))
        for r in rows
        if r.get("oma")
        for m in r["oma"]["candidates"]
    )
    lines += [
        "",
        (
            f"实测转速与主设置 SSI 候选频率共有 {nw} 段 nP 接近窗口。"
            if any(r.get("oma") for r in rows)
            else "有效窗内缺少可分析记录，nP 接近窗口未计算。"
        ),
        "逐通道门槛、候选及拒用原因、配对明细与窗口起止时间见 [analysis.json](analysis.json)。",
        "",
    ]
    return "\n".join(lines)


def postprocessing_provenance():
    if __package__:
        from . import modal_convergence
    else:
        import modal_convergence

    sources = (
        Path(__file__),
        Path(oma.__file__),
        Path(pilot.__file__),
        Path(server.__file__),
        Path(modal_convergence.__file__),
    )
    runtime = modal_convergence.runtime()
    return {
        "implementation_sha256": {path.name: server.file_hash(path) for path in sources},
        "runtime": {
            key: runtime[key]
            for key in ("platform", "machine", "python", "numpy", "scipy")
        },
    }


def select_seeds(healthy, seeds=None):
    """Use only complete healthy windows, in registration order, for automatic selection."""
    complete = {
        s: row["window"]
        for s, row in healthy.items()
        if "window" in row
        and row["window"]["reason"] in (None, "stationarity_gate_failed")
    }
    passed = [s for s in pilot.SEEDS if s in complete and complete[s]["usable"]]
    selected = []
    if seeds is not None:
        selected = list(seeds)
        status = "selected"
    elif any(s not in complete for s in pilot.SEEDS):
        status = "incomplete_healthy_records"
    elif len(passed) < server.SELECTED_SEED_COUNT:
        status = "insufficient_qualified_seeds"
    else:
        selected = passed[:server.SELECTED_SEED_COUNT]
        status = "selected"
    return {
        "registered_seeds": list(pilot.SEEDS),
        "passed_gate": passed,
        "selected_seeds": selected,
        "source": "command_line" if seeds is not None else "stationarity_gate",
        "status": status,
    }


def analyse_results(root, seeds=None):
    root = Path(root)
    manifest, digest = server.load_manifest(root)
    records = manifest["records"]
    if seeds is not None:
        planned = {r["seed"] for r in records if r["case"] == "healthy"}
        if (
            len(seeds) != server.SELECTED_SEED_COUNT
            or len(set(seeds)) != server.SELECTED_SEED_COUNT
            or not set(seeds) <= planned.intersection(pilot.SEEDS)
        ):
            raise ValueError(
                "--seed with --analyse must list exactly three distinct registered seeds"
            )
    run = server.read_json(root / "run.json")
    if run["case_manifest_sha256"] != digest:
        raise ValueError("run refers to a different case manifest SHA-256")
    cfg = manifest["configuration"]
    if (
        cfg["sample_hz"] != pilot.FS
        or cfg["required_effective_s"] != pilot.EFFECTIVE
        or cfg["stationarity"] != pilot.STABILITY
    ):
        raise ValueError(
            "unsupported sample rate, analysis duration or stationarity definition"
        )
    winds = {}

    def read_record(rec, row, missing_status="missing_record"):
        target = root / "cases" / rec["id"]
        if not target.exists():
            row["status"] = missing_status
        else:
            try:
                name = rec["wind_input"]
                if name not in winds:
                    winds[name] = server.wind_receipt(
                        root,
                        name,
                        manifest["wind_inputs"][name],
                        run["turbsim_sha256"],
                        require_box=False,
                    )
                row.update(analyse_record(root, manifest, rec, run, winds[name]))
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AssertionError,
                np.linalg.LinAlgError,
            ) as exc:
                row.update(status="invalid_record", reason=str(exc))

    rows = [{k: rec[k] for k in ("id", "seed", "case")} for rec in records]
    for rec, row in zip(records, rows):
        if rec["case"] == "healthy":
            read_record(rec, row)
    healthy = {r["seed"]: r for r in rows if r["case"] == "healthy"}
    selection = select_seeds(healthy, seeds)
    selected = selection["selected_seeds"]
    pairs = []
    for rec, row in zip(records, rows):
        if rec["case"] == "healthy":
            continue
        if not selected:
            read_record(rec, row, "pending_seed_selection")
        elif rec["seed"] not in selected:
            row["status"] = "inactive"
        else:
            read_record(rec, row)
            pairs.append(compare(healthy[rec["seed"]], row))
    result = {
        "case_manifest_sha256": digest,
        "outputs": run["outputs"],
        "order": cfg["order"],
        "purpose": cfg["purpose"],
        "required_effective_s": pilot.EFFECTIVE,
        "matching": oma.MATCHING,
        "c_basis": "healthy matched seeds, sample SD (ddof=1), mean fn and mean zeta, T=600 s",
        "order_proximity_hz": 2 / pilot.EFFECTIVE,
        "wind_verification": {
            n: {
                "sha256": w["bts_sha256"],
                "bts_present": (root / n).with_suffix(".bts").is_file(),
            }
            for n, w in winds.items()
        },
        "seed_selection": selection,
        "records": rows,
        "pairs": pairs,
        "healthy_spread": healthy_spread(healthy[s] for s in selected) if selected else [],
    }
    result.update(postprocessing_provenance())
    server.save(root / "analysis.json", result, compact=True)
    (root / "analysis.md").write_text(markdown(result), encoding="utf-8")
    print(root / "analysis.md")
    return result
