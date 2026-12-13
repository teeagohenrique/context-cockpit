# Cockpit de Contexto

[![CI](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml)
[![CodeQL](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/teeagohenrique/context-cockpit/badge)](https://scorecard.dev/viewer/?uri=github.com/teeagohenrique/context-cockpit)

> **Estrela Guia:** Antes de gastar tokens, decidir o que a IA precisa saber e mostrar ao humano, em um mapa vivo, o caminho que ele pode escolher.

Camada local-first de governança de conhecimento para desenvolvimento assistido por IA. Organiza fatos rígidos, resumos narrativos, restrições, critérios de pronto, decisões humanas (mini-ADRs), evidências e skills em SQLite, compila deterministicamente duas rotas comparáveis (**Rota de Foco** e **Rota de Cobertura**) sob o mesmo teto de orçamento e gera snapshots imutáveis em JSON e Markdown.

## Documentação
- [Especificação de Produto e Engenharia (v1.1)](docs/PRODUCT_SPEC.md)
- [Modelo de Domínio e Contratos](docs/DOMAIN_MODEL.md)
- [ADR-002 — Interface Web Local e Mapa Vivo](docs/ADR/ADR-002-interface-web-mapa-vivo.md)
- [Avaliação do Marco 3](docs/evaluacao-marco-3.md) e [Avaliação do Marco 4A (`ADR-014`)](docs/evaluacao-marco-4a.md)
- [Guia de Contribuição](CONTRIBUTING.md), [Código de Conduta](CODE_OF_CONDUCT.md) e [Política de Segurança](SECURITY.md)

## Como rodar localmente

### Primeira instalação (uma única vez)
```bash
pip install -e ".[api,dev]"
cd frontend && npm ci && npm run build && cd ..
```
*(Opcional: para popular o cenário demonstrável `User Management API`, execute `python examples/user-management-api/seed.py`.)*

### Iniciar no dia a dia (1 comando)
```bash
python -m cockpit --open
```
*(Ou simplesmente `cockpit --open` após o `pip install -e ".[api,dev]"`.)*

Por segurança, o servidor aceita por padrão apenas endereços de loopback (`127.0.0.1`, `localhost`, `::1`). Para expor em outra interface de rede confiável, é obrigatório informar `--allow-non-local` explicitamente (ex.: `python -m cockpit --host 0.0.0.0 --allow-non-local`).

Acesse **http://127.0.0.1:8000** no navegador. Nenhuma API key de LLM é necessária.

## Backup e Restauração Local (Windows / SQLite)
Todos os seus projetos, etapas, decisões, pacotes e resultados ficam em um único arquivo local: `data/cockpit.db` (ignorado pelo Git).
- **Backup rápido (PowerShell):** encerre o servidor (`Ctrl+C`) e execute:
  ```powershell
  Copy-Item data\cockpit.db "data\cockpit-backup-$(Get-Date -Format yyyyMMdd-HHmm).db"
  ```
- **Restauração:** encerre o servidor e substitua `data\cockpit.db` pela cópia desejada.
- **Migrações:** ao atualizar o repositório, o Cockpit aplica migrações SQLite automaticamente de forma atômica via `PRAGMA user_version`.

## Testes e Lint
```bash
pytest -v --cov=cockpit --cov-fail-under=80
ruff check src tests examples
npm --prefix frontend test -- --run
npm --prefix frontend run build
```
