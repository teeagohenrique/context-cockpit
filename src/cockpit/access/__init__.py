"""Pacote da camada de Governed Access (GA) do Cockpit de Contexto.

Este pacote concentra a persistência e os modelos institucionais de
autenticação, autorização e auditoria de acesso MCP. É separado dos
serviços de domínio e dos repositórios de entidades de negócio.

A GA futura (D3+) utilizará este pacote como base de persistência, sem
acessar o SQLite diretamente.
"""
