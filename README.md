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
- [Política de Segurança](SECURITY.md)

## Como rodar localmente (3 passos)

### 1. Instalar dependências Python e popular o cenário demonstrável (`User Management API`)
```bash
pip install -e ".[api,dev]"
python examples/user-management-api/seed.py
```

### 2. Gerar o build do frontend (React + Vite + Cytoscape.js)
```bash
cd frontend
npm ci
npm run build
cd ..
```

### 3. Iniciar o servidor local (API + Interface em uma única porta)
```bash
python -m uvicorn cockpit.api.app:app --host 127.0.0.1 --port 8000
```
Acesse **http://127.0.0.1:8000** no navegador. Nenhuma API key de LLM é necessária.

## Testes e Lint
```bash
pytest -v --cov=cockpit
ruff check src tests examples
```
