# Política de Segurança — Cockpit de Contexto

## Modelo de Segurança
O Cockpit de Contexto é uma aplicação **local-first**:
- O servidor HTTP local escuta apenas em `127.0.0.1` por padrão.
- Não envia telemetria nem dados de projeto para serviços externos no MVP.
- Skills externas são tratadas como conteúdo não confiável até revisão humana e registro de URL, `commit_sha`, `content_hash` e licença.
- O Cockpit **nunca executa scripts importados de skills automaticamente**.
- O filtro preventivo (`cockpit.domain.security.detect_secrets`) bloqueia cadastro e exportação quando detecta padrões de credenciais/chaves, sem jamais gravar o valor secreto em mensagens ou logs.

## Reporte de Vulnerabilidades
Se você identificar uma falha de segurança, **não abra uma issue pública** com detalhes exploráveis. Utilize o canal de reporte privado de segurança (*GitHub Security Advisories*) no repositório ou entre em contato diretamente com o mantenedor.
