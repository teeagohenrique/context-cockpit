# Contribuindo com o Cockpit de Contexto

Obrigado pelo interesse em contribuir com o **Cockpit de Contexto** (`context-cockpit`).

## Princípios do projeto
- **Local-first e determinístico:** o núcleo (`src/cockpit/`) não depende de API keys nem de LLMs externos (`ADR-003`).
- **Controle humano explícito:** nenhum conhecimento descoberto entra como `approved` silenciosamente (`ADR-013`, `ADR-014`).
- **Honestidade técnica:** toda mudança crítica exige testes automatizados e evidência real antes de declarar conclusão.

## Ambiente de desenvolvimento
```bash
pip install -e ".[api,dev]"
cd frontend && npm ci && npm run build && cd ..
```

Para subir o servidor local:
```bash
python -m cockpit
```

## Checklist antes de abrir um Pull Request
1. **Testes Python:** `pytest -v --cov=cockpit --cov-fail-under=80`
2. **Lint Python:** `ruff check src tests examples`
3. **Testes Frontend:** `npm --prefix frontend test -- --run`
4. **Build Frontend:** `npm --prefix frontend run build`
5. **Segurança:** não inclua credenciais, tokens, `.env` ou o banco local `data/cockpit.db` no commit.
6. **Documentação:** atualize `docs/` ou `database/migrations/README.md` se alterar contratos ou schema SQLite.
7. **Dependências de CI (`requirements-ci.txt`):** se alterar dependências em `pyproject.toml`, regenere `requirements-ci.txt` com `uv pip compile pyproject.toml requirements-ci-build.in --extra api --extra dev --extra mcp --universal --generate-hashes --python-version 3.11 --no-annotate -o requirements-ci.txt` e confirme `pytest tests/test_pinned_dependencies.py`.

## Reportando vulnerabilidades
Não abra issues públicas para falhas de segurança. Siga as instruções em [SECURITY.md](SECURITY.md).
