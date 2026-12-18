# OpenCode NVDA 2.2.0

Projeto de auditoria, correção e empacotamento do complemento NVDA **OpenCode NVDA**
para o OpenCode Desktop 2.x (Rune).

A versão **2.2.0** corrige a navegação pelos botões intercalados na cronologia
(por exemplo «Raciocínio 16s», «Compactada» ou «Executou 5 comandos»). As setas
percorrem o texto pela árvore **UIA** (cursor `TextInfo`) e, com base na geometria
dos retângulos UIA, integram botões compatíveis com `ExpandCollapsePattern` no
meio do texto. Ao chegar a um botão, o NVDA anuncia o nome, o papel e o estado
(«Raciocínio, 16 segundos, botão, recolhido»); `Espaço` ou `Enter` expande ou
recolhe o botão sem tirar o foco lógico da cronologia, e a seta para baixo
seguinte lê imediatamente o primeiro parágrafo revelado. A **API** local do
OpenCode só aceita endereços de loopback (127.0.0.1, localhost e ::1), sem
proxies nem redirecionamentos HTTP, para impedir que as credenciais saiam da
máquina. Continua a ser usada nos extras (`Alt+4`, `Alt+5`, `Alt+6`, `Alt+C`
inativo) e como cronologia virtual de último recurso, a seguir ao instantâneo
dos grupos UIA.

## Estado desta cópia

- `addon/` — código-fonte do complemento (`appModules/opencode-desktop.py`),
  `manifest.ini` e documentação em `pt_PT`, `en` e `es`.
- `tests/` — testes funcionais (`test_addon.py`), de botões intercalados
  (`test_inline_buttons.py`), segurança da API local (`test_api_security.py`)
  e desempenho (`test_performance.py`).
- `tools/build_addon.py` — valida sintaxe, gestos, manifest e UTF-8 e cria
  `dist/opencodeNvda-2.2.0.nvda-addon`.
- `backup/reference-2.1.1/` — cópia da versão instalada usada como referência.
- `dist/` — pacote final `.nvda-addon` (não é instalado automaticamente).

## Comandos principais

| Tecla | Ação |
| --- | --- |
| `Alt+1` | Entra na cronologia UIA no primeiro item (ou no botão que o anteceda). |
| `Alt+2` | Vai para a resposta ou texto mais recente da cronologia. |
| `Alt+3` | Sai da navegação e foca o campo de escrita do OpenCode. |
| `Alt+4` | Abre uma caixa de diálogo acessível para escrever e enviar mensagens pela API. |
| `Alt+5` | Anuncia o estado da sessão (agente, modelo, tokens, custo, permissões). |
| `Alt+6` | Lista as sessões recentes. |
| `Alt+C` | Copia a linha ou o botão atual; com a navegação inativa, copia a última resposta pela API. |
| `Seta abaixo` / `Seta acima` | Percorre linhas, botões intercalados, conteúdo expandido e itens de recurso. |
| `Home` / `End` | Primeiro e último item ou linha da cronologia. |
| `Enter` | Alterna o botão intercalado atual ou lê o texto completo do item/linha. |
| `Espaço` | Expande ou recolhe o botão intercalado atual; nos modos de recurso mantém o comportamento anterior. |
| `Escape` | Termina a navegação e devolve as setas à aplicação. |
| `NVDA+Ctrl+F12` | Gera o ficheiro de diagnóstico UIA e API. |

Sem navegação ativa, as setas, `Shift+Tab` e a caixa de escrita não são
intercetados. Os testes cobrem a não interferência com a caixa de escrita.

## Testar e construir

```powershell
python -X utf8 tests/test_addon.py
python -X utf8 tests/test_inline_buttons.py
python -X utf8 tests/test_api_security.py
python -X utf8 tests/test_performance.py
python -X utf8 tools/build_addon.py
```

O pacote final é criado em `dist/opencodeNvda-2.2.0.nvda-addon`.

## Documentação

- addon/doc/pt_PT/readme.html (também em addon/doc/readme.html)
- addon/doc/en/readme.html
- addon/doc/es/readme.html

## Licença

GPL-2.0-or-later. Autoria original das versões 1.x: Jorge Amaral. As versões 2.x
são uma reescrita da camada de acessibilidade assistida por IA.
