## Resumo
Descreva em poucas linhas o que este Pull Request altera e por quê.

## Evidências de verificação
- [ ] `pytest -v --cov=cockpit --cov-fail-under=80`
- [ ] `ruff check src tests examples`
- [ ] `npm --prefix frontend test -- --run`
- [ ] `npm --prefix frontend run build`

## Checklist de integridade e segurança
- [ ] Nenhuma credencial, token ou `data/cockpit.db` incluído no commit
- [ ] Alterações de schema/migração são atômicas e possuem teste de regressão
- [ ] Documentação atualizada (quando aplicável)
