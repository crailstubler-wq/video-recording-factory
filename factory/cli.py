from __future__ import annotations

import argparse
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
