"""
CLI entry point — `python -m cicd_agent` or `cicd-agent` command.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from dotenv import load_dotenv


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(
        prog="cicd-agent",
        description="CI/CD Pipeline Self-Healing Agent powered by Tongyi Qianwen",
    )
    sub = parser.add_subparsers(dest="command")

    # ── serve ────────────────────────────────────────────────────────────
    serve_p = sub.add_parser("serve", help="Start the webhook server")
    serve_p.add_argument("--host", default=None, help="Listen host (overrides WEBHOOK_HOST)")
    serve_p.add_argument("--port", type=int, default=None, help="Listen port (overrides WEBHOOK_PORT)")
    serve_p.add_argument("-v", "--verbose", action="store_true")

    # ── run ──────────────────────────────────────────────────────────────
    run_p = sub.add_parser("run", help="Run a one-shot healing cycle from CLI")
    run_p.add_argument("--project-id", type=int, required=True, help="GitLab project ID")
    run_p.add_argument("--pipeline-id", required=True, help="Pipeline ID")
    run_p.add_argument("--job-name", required=True, help="Failed job name")
    run_p.add_argument("--log-file", default="", help="Path to a build log file (reads stdin if omitted)")
    run_p.add_argument("--repo-path", default="", help="Local repository path")
    run_p.add_argument("-v", "--verbose", action="store_true")

    # ── analyze ──────────────────────────────────────────────────────────
    analyze_p = sub.add_parser("analyze", help="Analyze a build log (no fix/MR)")
    analyze_p.add_argument("--log-file", required=True, help="Path to build log file")
    analyze_p.add_argument("-v", "--verbose", action="store_true")

    # ── scan ─────────────────────────────────────────────────────────────
    scan_p = sub.add_parser("scan", help="Scan dependencies in a repository")
    scan_p.add_argument("--repo-path", required=True, help="Repository path")
    scan_p.add_argument("-v", "--verbose", action="store_true")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    verbose = getattr(args, "verbose", False)
    _setup_logging(verbose)

    # Lazy imports to avoid loading heavy deps for --help
    from cicd_agent.config import AppConfig

    config = AppConfig.get()

    if args.command == "serve":
        _cmd_serve(config, args)
    elif args.command == "run":
        _cmd_run(config, args)
    elif args.command == "analyze":
        _cmd_analyze(config, args)
    elif args.command == "scan":
        _cmd_scan(config, args)


def _cmd_serve(config, args) -> None:
    """Start the webhook server."""
    if args.host:
        config.settings.webhook_host = args.host
    if args.port:
        config.settings.webhook_port = args.port

    from cicd_agent.server import run_server
    run_server(config)


def _cmd_run(config, args) -> None:
    """Run a one-shot healing cycle."""
    import json
    from cicd_agent.agent.orchestrator import Orchestrator

    # Read log content
    if args.log_file:
        with open(args.log_file, "r", encoding="utf-8") as f:
            log_content = f.read()
    else:
        log_content = sys.stdin.read()

    orchestrator = Orchestrator(config)
    result = asyncio.run(orchestrator.handle_pipeline_failure(
        project_id=args.project_id,
        pipeline_id=args.pipeline_id,
        job_name=args.job_name,
        log_content=log_content,
        repo_path=args.repo_path,
    ))

    # Pretty-print the result
    output = {
        "status": result.status,
        "pipeline_id": result.pipeline_id,
        "job_name": result.job_name,
        "elapsed_seconds": round(result.elapsed_seconds, 1),
        "failure_analysis": result.failure_analysis.model_dump() if result.failure_analysis else None,
        "mr_url": result.mr_result.mr_url if result.mr_result else None,
        "error": result.error,
    }
    print(json.dumps(output, indent=2, ensure_ascii=False))


def _cmd_analyze(config, args) -> None:
    """Analyze a build log without creating an MR."""
    import json
    from cicd_agent.llm.client import DashScopeClient
    from cicd_agent.skills.log_analyzer import LogAnalyzer

    with open(args.log_file, "r", encoding="utf-8") as f:
        log_content = f.read()

    llm = DashScopeClient(
        api_key=config.settings.dashscope_api_key,
        model_name=config.model_name,
        temperature=config.temperature,
    )
    analyzer = LogAnalyzer(
        llm=llm,
        error_keywords=config.error_keywords,
        max_log_chars=config.max_log_chars,
    )
    result = analyzer.analyze(log_content)
    print(json.dumps(result.model_dump(), indent=2, ensure_ascii=False))


def _cmd_scan(config, args) -> None:
    """Scan dependencies."""
    import json
    from cicd_agent.llm.client import DashScopeClient
    from cicd_agent.skills.dependency_scanner import DependencyScanner

    llm = DashScopeClient(
        api_key=config.settings.dashscope_api_key,
        model_name=config.model_name,
        temperature=config.temperature,
    )
    scanner = DependencyScanner(llm=llm)
    reports = scanner.scan(args.repo_path)
    output = [r.model_dump() for r in reports]
    print(json.dumps(output, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
