# Política de Segurança — Cockpit de Contexto

## Modelo de Segurança
O Cockpit de Contexto é uma aplicação **local-first**:
- O servidor HTTP local escuta apenas em `127.0.0.1` por padrão.
- Não envia telemetria nem dados de projeto para serviços externos no MVP.
- Skills externas são tratadas como conteúdo não confiável até revisão humana e registro de URL, `commit_sha`, `content_hash` e licença.
- O Cockpit **nunca executa scripts importados de skills automaticamente**.
- No Markdown exportado, o corpo de skills externas é delimitado em `<untrusted_skill>` (neutralizando tentativas de fechar o próprio bloco). Isso é uma **mitigação estrutural**, não uma garantia absoluta de que o modelo de IA obedecerá ao aviso.
- O filtro preventivo (`cockpit.domain.security.detect_secrets`) bloqueia cadastro e exportação quando detecta padrões de credenciais/chaves, sem jamais gravar o valor secreto em mensagens ou logs.

## Reporte de Vulnerabilidades
Se você identificar uma falha de segurança, **não abra uma issue pública** com detalhes exploráveis.

Utilize o canal privado de Security Advisories do GitHub:
https://github.com/teeagohenrique/context-cockpit/security/advisories/new

Ou entre em contato diretamente com o mantenedor pelo repositório.

## Versões Suportadas
| Versão | Suportada | Prazo de resposta |
| :--- | :--- | :--- |
| 0.1.0 (`main`) | Sim | Até 5 dias úteis |

## Escaneamento de Segurança
Este repositório é escaneado continuamente por:
- **GitHub CodeQL** (Python e JavaScript/TypeScript)
- **OpenSSF Scorecard** (cadeia de suprimentos)
- **Dependabot** (atualização automática de dependências Python, Node.js e GitHub Actions)

## Dependências
Todas as GitHub Actions usadas nos workflows de CI estão fixas por commit SHA imutável. O Dependabot abre PRs automáticos para atualizar dependências; apenas PRs que passam nos checks de CI são mesclados.
