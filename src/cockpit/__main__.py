"""Ponto de entrada único para iniciar o servidor local do Cockpit de Contexto."""

from __future__ import annotations

import argparse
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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        import uvicorn
    except ImportError:
        print(
            "Dependências de API não instaladas. Execute: pip install -e \".[api]\"",
            file=sys.stderr,
        )
        return 1

    url = f"http://{args.host}:{args.port}"
    print(f"Cockpit de Contexto rodando em {url} (100% local · Ctrl+C para encerrar)")

    if args.open_browser:
        def _open_later() -> None:
            time.sleep(1.0)
            webbrowser.open(url)

        threading.Thread(target=_open_later, daemon=True).start()

    uvicorn.run(
        "cockpit.api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
