"""Verify returned operating records and compare qualified modes within a wind seed."""

from collections import Counter
from pathlib import Path

import numpy as np

if __package__:
    from . import bundle_runner as server, oma, operating_pilot as pilot
else:
    import bundle_runner as server
    import oma
    import operating_pilot as pilot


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
    row = {
        "wind_bts_sha256": wind["bts_sha256"],
        "output": saved["output"],
        "window": gate,
        "wall_s": saved["wall_s"],
        "cpu_s": saved["cpu_s"],
        "oma": None,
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
    result = oma.analyse(t, out.read(["Azimuth"])[sl, 0], out.read(native)[sl], labels)
    result["native_displacement_channels"] = dict(zip(labels, native))
    oma.add_wind_spectrum(result, out, sl)
    result["rpm_min_mean_max"] = [float(v) for v in (rpm.min(), rpm.mean(), rpm.max())]
    for i, mode in enumerate(result["candidates"]):
        mode["candidate"] = i + 1
        if mode["fn_hz"] is not None:
            mode["rpm_order_windows"] = order_windows(
                t,
                rpm,
                mode["fn_hz"],
                result["parameters"]["harmonics"],
                pilot.EFFECTIVE,
            )
    row["oma"] = result
    row["status"] = (
        "analysed"
        if any(c["usable"] for c in result["candidates"])
        else "no_usable_modes"
    )
    return row


def usable_modes(row):
    return (
        [m for m in row["oma"]["candidates"] if m["usable"]]
        if row and row.get("oma")
        else []
    )


def correspond(reference, candidates):
    if not reference or not candidates:
        return []
    labels = list(reference[0]["ssi_shape"]["components_re_im"])
    shapes = np.array(
        [
            [complex(*m["ssi_shape"]["components_re_im"][k]) for m in reference]
            for k in labels
        ]
    )
    return oma.match_modes([m["fn_hz"] for m in reference], shapes, candidates, labels)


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
    a, b = usable_modes(healthy), usable_modes(case)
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
        delta = other["fn_hz"] - ref["fn_hz"]
        pair["matches"].append(
            {
                "healthy_candidate": ref["candidate"],
                "case_candidate": other["candidate"],
                "healthy_fn_hz": ref["fn_hz"],
                "case_fn_hz": other["fn_hz"],
                "delta_fn_hz": delta,
                "delta_fn_percent": 100 * delta / ref["fn_hz"],
                "healthy_zeta": ref["zeta"],
                "case_zeta": other["zeta"],
                "delta_zeta": other["zeta"] - ref["zeta"],
                "mac": similarity,
            }
        )
    pair["unmatched_healthy"] = [
        m["candidate"] for i, m in enumerate(a) if i not in {x[0] for x in matches}
    ]
    pair["unmatched_case"] = [
        m["candidate"] for j, m in enumerate(b) if j not in {x[1] for x in matches}
    ]
    if matches:
        pair["status"] = (
            "partial"
            if pair["unmatched_healthy"] or pair["unmatched_case"]
            else "matched"
        )
    return pair


def healthy_spread(healthy):
    # A mode first observed at a later seed can still be compared with subsequent seeds.
    references, groups = [], []
    for row in healthy:
        candidates = usable_modes(row)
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
                    "candidate": mode["candidate"],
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
                "c": (
                    relative / oma.relative_sd_c1(mean, zeta, pilot.EFFECTIVE)
                    if sd is not None
                    else None
                ),
                "status": "estimated" if sd is not None else "insufficient_seeds",
            }
        )
    return spread


STATUS = {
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
}


def markdown(result):
    rows = result["records"]
    counts = Counter(r["status"] for r in rows)
    lines = [
        "# 运行模态分析",
        "",
        f"{len(rows)} 条计划记录，输出范围 `{result['outputs']}`。"
        + "，".join(f"{STATUS[k]} {v} 条" for k, v in counts.items())
        + "。",
        "",
        "| 风种子 | 算例 | 记录状态 | 可用模态数 |",
        "|---|---|---|---:|",
    ]
    for r in rows:
        n = str(len(usable_modes(r))) if r.get("oma") else "—"
        lines.append(f"| {r['seed']} | {r['case']} | {STATUS[r['status']]} | {n} |")
    lines += ["", "## 同风健康配对", ""]
    pairs = result["pairs"]
    lines.append(
        "，".join(
            f"{STATUS[k]} {v} 组"
            for k, v in Counter(p["status"] for p in pairs).items()
        )
        + "。"
    )
    if any(p["matches"] for p in pairs):
        lines += [
            "",
            "| 种子／算例 | 健康频率 Hz | 频移 mHz | 频移 % | 健康／扰动阻尼比 | MAC |",
            "|---|---:|---:|---:|---|---:|",
        ]
        for p in pairs:
            for m in p["matches"]:
                lines.append(
                    f"| {p['seed']}／{p['case']} | {m['healthy_fn_hz']:.5f} | "
                    f"{m['delta_fn_hz']*1000:+.3f} | {m['delta_fn_percent']:+.3f} | "
                    f"{m['healthy_zeta']:.5f}／{m['case_zeta']:.5f} | {m['mac']:.4f} |"
                )
    lines += ["", "## 健康频率散布与运行误差常数", ""]
    if result["healthy_spread"]:
        lines += [
            "| 平均频率 Hz | 健康种子数 | 样本标准差 mHz | c |",
            "|---:|---:|---:|---:|",
        ]
        for group in result["healthy_spread"]:
            sd = "—" if group["sd_hz"] is None else f"{1000*group['sd_hz']:.3f}"
            c = "—" if group["c"] is None else f"{group['c']:.3f}"
            lines.append(
                f"| {group['mean_fn_hz']:.5f} | {group['n']}/{group['expected_seeds']} | {sd} | {c} |"
            )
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
            f"实测转速与 SSI 候选频率共有 {nw} 段 nP 接近窗口。"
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


def analyse_results(root):
    root = Path(root)
    manifest, digest = server.load_manifest(root)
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
    rows, winds = [], {}
    for rec in manifest["records"]:
        row = {k: rec[k] for k in ("id", "seed", "case")}
        target = root / "cases" / rec["id"]
        if not target.exists():
            row["status"] = "missing_record"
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
                np.linalg.LinAlgError,
            ) as exc:
                row.update(status="invalid_record", reason=str(exc))
        rows.append(row)
    healthy = {r["seed"]: r for r in rows if r["case"] == "healthy"}
    pairs = [compare(healthy[r["seed"]], r) for r in rows if r["case"] != "healthy"]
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
        "records": rows,
        "pairs": pairs,
        "healthy_spread": healthy_spread(healthy.values()),
    }
    result.update(postprocessing_provenance())
    server.save(root / "analysis.json", result, compact=True)
    (root / "analysis.md").write_text(markdown(result), encoding="utf-8")
    print(root / "analysis.md")
    return result
