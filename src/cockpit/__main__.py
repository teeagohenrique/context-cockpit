"""Ponto de entrada único para iniciar o servidor local do Cockpit de Contexto."""

from __future__ import annotations

import argparse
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
    parser.add_argument(
        "--allow-non-local",
        action="store_true",
        help="Permite bind fora de loopback (127.0.0.1/localhost). Use apenas em rede confiável.",
    )
    return parser


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.host not in _LOOPBACK_HOSTS and not args.allow_non_local:
        print(
            f"Erro de segurança: --host '{args.host}' expõe a API local fora de loopback. "
            "Use 127.0.0.1 (padrão) ou informe --allow-non-local explicitamente.",
            file=sys.stderr,
        )
        return 2
    if args.host not in _LOOPBACK_HOSTS:
        print(
            f"AVISO: expondo Cockpit em '{args.host}' (--allow-non-local ativo).",
            file=sys.stderr,
        )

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

    os.environ["COCKPIT_PORT"] = str(args.port)
    uvicorn.run(
        "cockpit.api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
