from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path



def cmd_init(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.ingest import ingest_project_inputs

    proj = Path(args.project).resolve()
    (proj / "inputs").mkdir(parents=True, exist_ok=True)
    ctx_path = ingest_project_inputs(proj)
    print(f"[OK] 项目已初始化并完成素材扫描: {ctx_path}")
    return 0


def cmd_ingest_ppt(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.ppt_ingest import ingest_ppt_preserve
    from factory.preview import render_script_preview

    deck_path = Path(args.deck).resolve()
    proj = Path(args.project).resolve()
    proj.mkdir(parents=True, exist_ok=True)
    script = ingest_ppt_preserve(deck_path=deck_path, project_dir=proj, tts_profile=args.tts)
    preview_md = render_script_preview(script, proj / "script_preview.md")
    print(f"[OK] PPT 导入完成 ({len(script.scenes)} 页):")
    print(f"  - 分镜脚本: {proj / 'script.yaml'}")
    print(f"  - 审阅摘要: {preview_md}")
    return 0


def cmd_preview(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.preview import render_script_preview
    from factory.schema import load_script

    proj = Path(args.project).resolve()
    script = load_script(proj / "script.yaml")
    preview_md = render_script_preview(script, proj / "script_preview.md")
    print(f"[OK] 分镜审阅稿已更新: {preview_md}")
    return 0


def cmd_clone_voice(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.tts.volc_clone import clone_personal_voice

    entry = clone_personal_voice(
        config=cfg,
        audio_path=Path(args.audio).resolve(),
        alias=args.alias,
        speaker_id=args.speaker_id or "",
        custom_speaker_id=args.custom_id or "",
        reference_text=args.text or "",
    )
    print(f"[OK] 个人声音克隆已注册: alias={entry['alias']} speaker_id={entry['speaker_id']}")
    if entry.get("demo_audio_path"):
        print(f"  - 试听样音已下载: {entry['demo_audio_path']}")
    if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
        print(
            f"  - [费用保护] 请先试听确认满意后运行: python3 -m factory.cli confirm-voice --alias {entry['alias']}"
        )
    return 0


def cmd_confirm_voice(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    entry = cfg.registry.confirm(args.alias)
    print(f"[OK] 个人克隆音色 '{entry['alias']}' ({entry['speaker_id']}) 已确认激活，可用于 `--tts {entry['alias']}` 正式录制。")
    return 0


def cmd_build(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.assembler import assemble_final_videos
    from factory.preview import render_script_preview
    from factory.qa import run_qa_checks
    from factory.renderer import render_all_scenes
    from factory.schema import load_script, save_script
    from factory.timeline import build_timeline_and_srt
    from factory.tts import create_tts_provider

    proj = Path(args.project).resolve()
    script_path = proj / "script.yaml"
    if not script_path.exists():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    changed = False
    if args.tts:
        script.meta.tts.profile = args.tts
        script.meta.tts.provider = ""
        changed = True
    if args.aspect:
        script.meta.aspect_ratio = args.aspect
        changed = True
    if changed:
        save_script(script, script_path)

    render_script_preview(script, proj / "script_preview.md")

    tts = create_tts_provider(
        config=cfg,
        cache_dir=proj / "work" / "tts_cache",
        profile=script.meta.tts.profile,
        explicit_provider=script.meta.tts.provider,
        explicit_voice=script.meta.tts.voice,
        explicit_resource_id=script.meta.tts.resource_id,
        speed=script.meta.tts.speed,
    )
    try:
        print(f"[1/4] 正在合成语音并计算 24kHz 采样级时间轴 (档位={tts.voice.profile}, 引擎={tts.voice.provider}, 音色={tts.voice.voice})...")
        manifest, srt_path = build_timeline_and_srt(script, proj, tts)
    finally:
        tts.close()

    print(f"[2/4] 正在渲染 {len(script.scenes)} 个分镜切片 ({manifest.width}x{manifest.height} @ {manifest.fps}fps, 总时长 {manifest.total_duration_ms/1000:.1f}s)...")
    slices = render_all_scenes(
        script=script,
        manifest=manifest,
        project_dir=proj,
        stage_dir=cfg.root_dir / "stage",
        include_clean=(not args.skip_clean),
    )

    print("[3/4] 正在进行响度标准化 (-16 LUFS) 与无损合片...")
    outputs = assemble_final_videos(
        manifest=manifest,
        project_dir=proj,
        rendered_slices=slices,
        srt_path=srt_path,
    )

    print("[4/4] 正在执行成品自动化质检...")
    report = run_qa_checks(project_dir=proj, manifest=manifest, srt_path=srt_path)
    if not report["passed"]:
        print(f"[FAIL] 质检未通过:\n{json.dumps(report, ensure_ascii=False, indent=2)}", file=sys.stderr)
        return 1

    print(f"[DONE] 视频录制完成并通过自动质检！")
    print(f"  - 带字幕成品 MP4 : {outputs['burned_mp4']}")
    if "clean_mp4" in outputs:
        print(f"  - 纯净软字幕 MP4 : {outputs['clean_mp4']}")
    print(f"  - 同步 SRT 字幕  : {outputs['srt']}")
    print(f"  - 分镜缩略总览图 : {proj / 'output' / 'contact_sheet.jpg'}")
    return 0


def cmd_qa(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.qa import run_qa_checks
    from factory.schema import TimelineManifest

    proj = Path(args.project).resolve()
    manifest = TimelineManifest.model_validate_json((proj / "work" / "timeline.json").read_text(encoding="utf-8"))
    srt_path = proj / "output" / f"{proj.name}.srt"
    report = run_qa_checks(project_dir=proj, manifest=manifest, srt_path=srt_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


def _fmt_sec_span(start_s: object, end_s: object) -> str:
    if start_s is None and end_s is None:
        return "-"
    try:
        s = float(start_s or 0.0)
        e = float(end_s if end_s is not None else s)
    except (TypeError, ValueError):
        return "-"
    def _mmss(val: float) -> str:
        total = max(0, int(round(val)))
        return f"{total // 60:02d}:{total % 60:02d}"
    return f"{_mmss(s)}–{_mmss(e)}" if abs(e - s) >= 0.5 else _mmss(s)


def _filter_supported_kwargs(fn, kwargs: dict) -> dict:
    try:
        params = inspect.signature(fn).parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return kwargs
        return {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):
        return kwargs


def cmd_eval(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.video_eval import evaluate_mp4_standalone, evaluate_project

    target = Path(args.project).resolve()
    ref_audio = Path(args.reference_audio).resolve() if args.reference_audio else None
    expect_audio = not bool(args.no_audio_expected)
    enable_asr = bool(args.enable_asr)
    enable_ocr = not bool(args.no_ocr)

    if target.is_file() and target.suffix.lower() == ".mp4":
        sibling_srt = target.with_suffix(".srt")
        standalone_kwargs = _filter_supported_kwargs(
            evaluate_mp4_standalone,
            {
                "srt_path": sibling_srt if sibling_srt.is_file() else None,
                "reference_audio_path": ref_audio,
                "expect_audio": expect_audio,
                "enable_asr": enable_asr,
                "enable_ocr": enable_ocr,
            },
        )
        report = evaluate_mp4_standalone(target, **standalone_kwargs)
    else:
        proj_kwargs = _filter_supported_kwargs(
            evaluate_project,
            {
                "config": cfg,
                "use_vlm": bool(args.use_vlm),
                "enable_asr": enable_asr,
                "enable_ocr": enable_ocr,
                "reference_audio_path": ref_audio,
                "expect_audio": expect_audio,
                "write_report": True,
            },
        )
        report = evaluate_project(target, **proj_kwargs)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = report.get("deliverable_status", "UNKNOWN")
        gate = report.get("technical_gate", "-")
        blocking = bool(report.get("has_blocking_failure"))
        sha = str(report.get("artifact_sha256") or "")[:12]
        print(f"[EVAL] 交付状态: {status} | 技术门槛: {gate} | P0阻断: {'是' if blocking else '否'} | SHA256: {sha or '-'}")
        checks = report.get("checks") or []
        if checks:
            print("  程序化检查:")
            for chk in checks:
                mark = "!" if chk.get("blocking") and chk.get("status") == "FAIL" else " "
                print(f"   {mark}[{chk.get('status', '-')}] {chk.get('id', '-')}: {chk.get('evidence', '')}")
        dims = report.get("dimensions") or {}
        if isinstance(dims, dict) and dims:
            print("  6 维独立评审 (不以总分抵消阻断项):")
            for dim_id, dim in dims.items():
                label = dim.get("label") or dim_id
                score = dim.get("score_1_to_5", "-")
                st = dim.get("status", "-")
                w = dim.get("weight")
                w_str = f" 权重={int(round(float(w) * 100))}%" if isinstance(w, (int, float)) else ""
                print(f"    - {label}: {score}/5 [{st}]{w_str}")
        issues = report.get("issues") or []
        if issues:
            print(f"  定位问题 ({len(issues)} 项):")
            for iss in issues:
                span = _fmt_sec_span(iss.get("time_start_s"), iss.get("time_end_s"))
                rep_tag = " [可局修]" if iss.get("repairable") else ""
                print(
                    f"    - [{iss.get('severity', 'info')}] {iss.get('id', '-')} "
                    f"({iss.get('scene_id') or '全局'} @ {span}){rep_tag}: {iss.get('evidence', '')}"
                )
        else:
            print("  定位问题: 0 项")

    return 0 if not report.get("has_blocking_failure") else 1


def cmd_eval_repair(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.eval_repair import repair_eval_issues

    proj = Path(args.project).resolve()
    result = repair_eval_issues(
        proj,
        config=cfg,
        issue_ids=args.issue or None,
        scene_ids=args.scene or None,
        max_rounds=int(args.max_rounds),
        allow_llm=(not bool(args.no_llm)),
        skip_clean=(True if args.skip_clean else None),
    )
    preserved = result.get("preserved_scenes") or []
    rerendered = result.get("rerendered_scenes") or []
    protected = result.get("skipped_protected_scenes") or []
    resolved = result.get("resolved_issue_ids") or []
    remaining = result.get("remaining_issue_ids") or []
    dur_s = result.get("rework_duration_s", 0.0)

    print(
        f"[REPAIR] 状态变化: {result.get('before_status', '-')} -> {result.get('after_status', '-')} "
        f"(轮次 {result.get('rounds_run', 0)}/{result.get('max_rounds', args.max_rounds)}, 耗时 {dur_s:.1f}s)"
    )
    print(f"  - 保留缓存场景 ({len(preserved)}): {', '.join(preserved) if preserved else '无'}")
    print(f"  - 仅重渲染场景 ({len(rerendered)}): {', '.join(rerendered) if rerendered else '无'}")
    if protected:
        print(f"  - 保护跳过场景 ({len(protected)}): {protected}")
    print(f"  - 已解决问题 ({len(resolved)}): {', '.join(resolved) if resolved else '无'}")
    print(f"  - 仍待处理 ({len(remaining)}): {', '.join(remaining) if remaining else '无'}")
    if result.get("handoff_to_human"):
        print(f"  - [交人复核] {result.get('handoff_reason') or '达到自动修复上限或存在受保护项，请人工处理。'}")

    return 0 if result.get("ok") else 1


def cmd_eval_bench(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    import tempfile

    from evals.runner import (
        load_benchmark_suite,
        run_historical_pilot_regression,
        run_synthetic_negative_suite,
    )

    if args.regression:
        pilot_dir = Path(args.pilot_dir).resolve() if args.pilot_dir else None
        hist = run_historical_pilot_regression(pilot_metrics_path=pilot_dir)
        with tempfile.TemporaryDirectory(prefix="video_eval_bench_") as td:
            synth = run_synthetic_negative_suite(Path(td))
        combined = {
            "ok": bool(hist["passed"] and synth["passed"]),
            "historical_pilot": hist,
            "synthetic_negative": synth,
        }
        if args.output:
            out_path = Path(args.output).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[OK] 回归报告已写入: {out_path}")
        print(
            f"[BENCH-REGRESSION] 总体: {'PASS' if combined['ok'] else 'FAIL'} | "
            f"历史试点召回: {hist['defects_recalled']}/{hist['defects_total']} (误放行={hist['false_passes']}) | "
            f"合成负例召回: {synth['defects_recalled']}/{synth['defects_total']} (误放行={synth['false_passes']}, 平均耗时={synth['avg_latency_s']}s)"
        )
        if not combined["ok"]:
            for msg in (hist.get("assertions_failed") or []) + (synth.get("assertions_failed") or []):
                print(f"  [FAIL] {msg}", file=sys.stderr)
        return 0 if combined["ok"] else 1

    suite = load_benchmark_suite()
    tasks = suite.get("tasks") or []
    if args.output:
        out_path = Path(args.output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(suite, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[OK] 评测集清单已导出: {out_path}")
    print(f"[BENCH] {suite.get('suite_name', 'benchmark')} (共 {len(tasks)} 项任务):")
    for t in tasks:
        print(
            f"  - {t['id']:8s} | {t['category']:18s} | {t['aspect_ratio']:4s} | "
            f"{str(t.get('target_duration_sec', '-')):>4s}s | {t['skill_id']:20s} | {t['title']} [{t.get('status', 'defined')}]"
        )
    return 0


def cmd_harness(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.harness import run_production_harness

    proj = Path(args.project).resolve()

    def _on_progress(cur: int, tot: int, msg: str) -> None:
        if not args.json:
            pct = int(round((cur / max(1, tot)) * 100))
            print(f"[{pct:3d}%] {msg}", flush=True)

    result = run_production_harness(
        proj,
        config=cfg,
        brief=args.brief or "",
        aspect_ratio=args.aspect or None,
        theme=args.theme or None,
        fps=args.fps,
        tts_profile=args.tts or "",
        reuse_existing_plan=bool(args.reuse_plan),
        skip_clean=(not bool(args.include_clean)),
        enable_vlm_review=(not bool(args.no_vlm)),
        enable_eval_vlm=(not bool(args.no_vlm)),
        enable_eval_asr=(not bool(args.no_asr)),
        max_auto_heal_rounds=max(0, int(args.max_heal)),
        on_progress=_on_progress,
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = result.get("deliverable_status") or "-"
        blocking = bool(result.get("has_blocking_failure"))
        total_s = float(result.get("total_duration_s") or 0.0)
        ppt_tag = " | 原画PPT保真保护" if result.get("ppt_preserved") else ""
        print(
            f"[HARNESS] 状态: {status} | P0阻断: {'是' if blocking else '否'} | "
            f"总耗时: {total_s:.1f}s | 分镜: {result.get('scene_count', 0)} 幕{ppt_tag}"
        )
        timings = result.get("stages_timing_s") or {}
        if isinstance(timings, dict) and timings:
            parts = [f"{k}={float(v):.1f}s" for k, v in timings.items()]
            print(f"  - 阶段耗时: {', '.join(parts)}")
        archs = result.get("archetypes") or []
        if archs:
            print(f"  - 视觉版型: {' -> '.join(str(a) for a in archs)}")
        healed = result.get("auto_healed_scenes") or []
        preserved = result.get("preserved_scenes") or []
        resolved = result.get("resolved_issue_ids") or []
        remaining = result.get("remaining_issue_ids") or []
        print(
            f"  - 自动自愈: {'已触发' if result.get('auto_heal_triggered') else '无需自愈'} | "
            f"自愈幕: {', '.join(healed) if healed else '无'} | "
            f"保留缓存: {len(preserved)} 幕"
        )
        if resolved or remaining:
            print(
                f"  - 自愈问题: 已解决={', '.join(resolved) if resolved else '无'} | "
                f"待复核={', '.join(remaining) if remaining else '无'}"
            )
        dims = result.get("dimensions_summary") or {}
        if isinstance(dims, dict) and dims:
            print("  - 6 维最终评分:")
            for dim_id, d in dims.items():
                label = d.get("label") or dim_id
                print(f"      * {label}: {d.get('score_1_to_5', '-')}/5 [{d.get('status', '-')}]")
        print(f"  - 成品 MP4: {result.get('mp4_path') or '-'}")

    return 0 if not result.get("has_blocking_failure") else 1


def cmd_ui(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    import threading
    import webbrowser

    from factory.web import create_app

    host = args.host
    port = int(args.port)
    url = f"http://{host}:{port}"
    app = create_app(root_dir=cfg.root_dir)
    print(f"[UI] 视频录制工厂本地工作台已启动: {url}")
    print("[UI] 按 Ctrl+C 退出服务。")
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)
    return 0


def cmd_service(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    from factory.service import install_service, restart_service, service_status, stop_service

    action = args.action
    host = args.host
    port = int(args.port)
    if action == "install":
        info = install_service(cfg.root_dir, host=host, port=port)
        print(f"[OK] macOS 常驻后台服务已安装并启动: {info['url']}")
        print(f"     Plist: {info['plist']}")
        print(f"     日志: {info['stdout_log']}")
        if not info["ready"]:
            print(f"[警告] 服务刚启动尚未就绪，请检查错误日志: {info['stderr_log']}", file=sys.stderr)
            return 1
        return 0
    if action == "status":
        print(json.dumps(service_status(host=host, port=port), ensure_ascii=False, indent=2))
        return 0
    if action == "restart":
        ok = restart_service(host=host, port=port)
        print(f"[OK] 常驻服务已重启: http://{host}:{port}" if ok else "[警告] 重启后暂未响应，请查看日志")
        return 0 if ok else 1
    if action == "stop":
        stop_service(remove_plist=False)
        print("[OK] 常驻服务已停止（下次开机仍会自启；如需彻底移除请运行 service uninstall）。")
        return 0
    if action == "uninstall":
        stop_service(remove_plist=True)
        print("[OK] 已停止并卸载 macOS 常驻服务。")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factory", description="视频录制工厂 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化视频任务并扫描 inputs/ 文档与图片素材")
    p_init.add_argument("project", help="项目路径，如 projects/my-video")

    p_ppt = sub.add_parser("ingest-ppt", help="导入 PPTX 或幻灯片 PDF（幻灯片画面模式）")
    p_ppt.add_argument("deck", help=".pptx 或 .pdf 文件路径")
    p_ppt.add_argument("--project", required=True, help="目标项目目录，如 projects/ppt-demo")
    p_ppt.add_argument("--tts", default="free", help="默认语音档位: free | draft | pro | my-voice")

    p_prev = sub.add_parser("preview", help="校验 script.yaml 并生成 script_preview.md")
    p_prev.add_argument("project", help="项目目录")

    p_clone = sub.add_parser("clone-voice", help="上传 10~20 秒个人录音，使用火山豆包 V3 复刻个人音色")
    p_clone.add_argument("--audio", required=True, help="个人录音文件路径 (.wav/.m4a/.mp3)")
    p_clone.add_argument("--speaker-id", default="", help="火山预付费音色槽位 ID（如 S_xxxxxx）")
    p_clone.add_argument("--custom-id", default="", help="火山后付费自定义音色 ID（8位以上字母开头）")
    p_clone.add_argument("--alias", default="my-voice", help="本地音色别名（默认 my-voice）")
    p_clone.add_argument("--text", default="", help="录音对应的朗读文本（可选，推荐提供以提升复刻精度）")

    p_conf = sub.add_parser("confirm-voice", help="试听满意后确认激活后付费个人克隆音色")
    p_conf.add_argument("--alias", default="my-voice", help="本地音色别名")

    p_build = sub.add_parser("build", help="执行配音、时间轴对齐、切片渲染、合片与质检")
    p_build.add_argument("project", help="项目目录")
    p_build.add_argument("--tts", default="", help="覆盖语音档位: free | draft | pro | my-voice")
    p_build.add_argument("--aspect", choices=["16:9", "9:16"], default="", help="覆盖画幅比例")
    p_build.add_argument("--skip-clean", action="store_true", help="仅生成带烧录字幕成品 MP4，跳过无字幕纯净版以提速")

    p_qa = sub.add_parser("qa", help="单独运行成品自动质检")
    p_qa.add_argument("project", help="项目目录")

    p_eval = sub.add_parser("eval", help="运行独立交付评审 (Video Eval V1)，支持项目目录或单个 MP4")
    p_eval.add_argument("project", help="项目目录或独立 .mp4 成片路径")
    p_eval.add_argument("--use-vlm", action="store_true", help="启用独立多模态评审模型复核（仅项目模式）")
    p_eval.add_argument("--enable-asr", action="store_true", default=False, help="启用独立 ASR 语音听审转写核查")
    p_eval.add_argument("--no-ocr", action="store_true", default=False, help="关闭本地画数时序 OCR 核查")
    p_eval.add_argument("--reference-audio", default="", help="可选同源参考旁白 WAV 路径")
    p_eval.add_argument("--no-audio-expected", action="store_true", help="声明该视频为无声视频（关闭缺音轨阻断）")
    p_eval.add_argument("--json", action="store_true", help="输出完整 eval_report JSON")

    p_repair = sub.add_parser("eval-repair", help="按独立评审 Issues 执行局部精准修复与增量重渲")
    p_repair.add_argument("project", help="项目目录")
    p_repair.add_argument("--issue", action="extend", nargs="+", default=[], help="指定要修复的 issue ID（可传多个）")
    p_repair.add_argument("--scene", action="extend", nargs="+", default=[], help="指定要修复的 scene ID（可传多个）")
    p_repair.add_argument("--max-rounds", type=int, default=2, help="最大自动修复轮数（上限 2 轮）")
    p_repair.add_argument("--no-llm", action="store_true", help="禁用大模型改写，仅执行确定性局部修复")
    p_repair.add_argument("--skip-clean", action="store_true", help="局部重渲时跳过纯净版 MP4")

    p_bench = sub.add_parser("eval-bench", help="查看 10 项最小评测集或运行历史试点+合成负例回归")
    p_bench.add_argument("--list", action="store_true", help="列出 10 项固定评测任务")
    p_bench.add_argument("--regression", action="store_true", help="运行历史试点 + FFmpeg 合成负例回归验证")
    p_bench.add_argument("--pilot-dir", default="", help="可选历史试点 evidence 目录路径")
    p_bench.add_argument("--output", default="", help="将结果 JSON 保存到指定路径")

    p_harness = sub.add_parser("harness", help="端到端全自动制片编排（策划 → 60fps动效+审图 → 录制合片 → 独立评审与自愈）")
    p_harness.add_argument("project", help="项目目录")
    p_harness.add_argument("--brief", default="", help="讲解侧重点（可选，覆盖 launch_config.focus_brief）")
    p_harness.add_argument("--aspect", choices=["16:9", "9:16", "3:4"], default="", help="画幅比例覆盖")
    p_harness.add_argument("--theme", default="", help="视觉风格主题覆盖（如 editorial-motion）")
    p_harness.add_argument("--fps", type=int, default=None, help="帧率覆盖（如 60 或 30）")
    p_harness.add_argument("--tts", default="", help="配音档位或音色键（如 draft | pro | volc:... | qwen:...）")
    p_harness.add_argument("--reuse-plan", action="store_true", help="如已有 work/director_plan.json 则直接复用")
    p_harness.add_argument("--no-vlm", action="store_true", help="关闭生成期与评审期 VLM 多模态视觉复核")
    p_harness.add_argument("--no-asr", action="store_true", help="关闭评审期 ASR 独立听审转写核查")
    p_harness.add_argument("--max-heal", type=int, default=1, help="最大自动自愈轮数（默认 1，设为 0 关闭自愈）")
    p_harness.add_argument("--include-clean", action="store_true", help="同时渲染无字幕纯净版 MP4（默认跳过以提速）")
    p_harness.add_argument("--json", action="store_true", help="输出完整 Harness 汇总 JSON")

    p_ui = sub.add_parser("ui", help="启动本地 Web 可视化工作台")
    p_ui.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    p_ui.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p_ui.add_argument("--no-open", action="store_true", help="启动时不自动打开系统浏览器")

    p_svc = sub.add_parser("service", help="管理 macOS 开机自启/崩溃自动拉起常驻后台服务 (launchd)")
    p_svc.add_argument("action", choices=["install", "status", "restart", "stop", "uninstall"], help="服务操作")
    p_svc.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_svc.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    from factory.config import FactoryConfig

    cfg = FactoryConfig.from_root()
    dispatch = {
        "init": cmd_init,
        "ingest-ppt": cmd_ingest_ppt,
        "preview": cmd_preview,
        "clone-voice": cmd_clone_voice,
        "confirm-voice": cmd_confirm_voice,
        "build": cmd_build,
        "qa": cmd_qa,
        "eval": cmd_eval,
        "eval-repair": cmd_eval_repair,
        "eval-bench": cmd_eval_bench,
        "harness": cmd_harness,
        "ui": cmd_ui,
        "service": cmd_service,
    }
    try:
        return dispatch[args.command](args, cfg)
    except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
