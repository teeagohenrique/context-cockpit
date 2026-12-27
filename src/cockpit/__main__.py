"""Ponto de entrada único para iniciar o servidor local do Cockpit de Contexto."""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import threading
import time
import webbrowser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cockpit",
        description="Inicia o servidor local do Cockpit de Contexto (API + Interface Web).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Endereço de bind local (padrão: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Porta HTTP local (padrão: 8000).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Ativa recarregamento automático em desenvolvimento.",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="Abre automaticamente a interface no navegador padrão.",
    )
    return parser


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.host not in _LOOPBACK_HOSTS:
        print(
            f"Erro de segurança: --host '{args.host}' não é permitido porque a API local "
            "não possui autenticação. Use apenas endereços de loopback (127.0.0.1, localhost ou ::1).",
            file=sys.stderr,
        )
        return 2

    try:
        import uvicorn
    except ImportError:
        print(
            "Dependências de API não instaladas. Execute: pip install -e \".[api]\"",
            file=sys.stderr,
        )
        return 1

    os.environ["COCKPIT_PORT"] = str(args.port)
    url = f"http://{args.host}:{args.port}"
    print(f"Cockpit de Contexto rodando em {url} (100% local · Ctrl+C para encerrar)")

    if args.reload:
        if args.open_browser:
            def _open_later() -> None:
                time.sleep(1.0)
                webbrowser.open(url)

            threading.Thread(target=_open_later, daemon=True).start()
        uvicorn.run(
            "cockpit.api.app:app",
            host=args.host,
            port=args.port,
            reload=True,
        )
        return 0

    enable_mcp = os.environ.get("COCKPIT_MCP_ENABLED", "").strip().lower() in {"1", "true"}
    if enable_mcp and importlib.util.find_spec("mcp") is None:
        print(
            "Erro: COCKPIT_MCP_ENABLED está ativo, mas o pacote 'mcp' não está instalado. "
            "Instale o extra opcional com: pip install -e .[mcp]",
            file=sys.stderr,
        )
        return 1

    from cockpit.api.app import create_app
    from cockpit.mcp_entrypoint import launch_wired_execution_mcp_server

    app_instance = create_app(
        port=args.port,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=enable_mcp,
        enable_mcp=enable_mcp,
    )
    code = app_instance.state.session_manager.initial_bootstrap_code
    bootstrap_url = f"{url}/?bootstrap={code}" if code else url
    print(f"URL de bootstrap único da sessão local: {bootstrap_url}")

    if args.open_browser:
        def _open_later() -> None:
            time.sleep(1.0)
            webbrowser.open(bootstrap_url)

        threading.Thread(target=_open_later, daemon=True).start()

    uvicorn.run(
        app_instance,
        host=args.host,
        port=args.port,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
