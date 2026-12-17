# OpenCode NVDA

Complemento experimental para melhorar a utilização do OpenCode Desktop com o leitor de ecrã NVDA.

- Autor e responsável pelo projeto: Jorge Amaral.
- Versão: 1.19.
- Idioma principal: português europeu.
- Documentação adicional: inglês e espanhol.

## Funcionalidades

- Alt+1: entra na cronologia e começa pelo primeiro elemento atualmente visível.
- Alt+2: desloca a cronologia até à resposta mais recente e coloca o foco no botão «Copiar resposta».
- Alt+3: coloca o foco no campo de escrita do OpenCode.
- Setas para cima e para baixo: percorrem os elementos da cronologia, incluindo os novos passos e resultados que vão surgindo durante uma atividade.
- Ao chegar ao fim dos elementos disponíveis, uma nova pressão na seta para baixo solicita uma atualização da cronologia, sem sondagem periódica nem varrimento pesado a cada tecla.
- Espaço: expande ou recolhe a atividade selecionada.
- Shift+Tab: mantém o comportamento normal do NVDA e do OpenCode; não é intercetado pelo complemento.
- NVDA+Ctrl+F12: cria um ficheiro de diagnóstico.

Quando o foco está no campo de escrita, as setas mantêm o comportamento normal do OpenCode, incluindo a navegação pelo histórico de prompts.

## Estado e limitações

Esta versão é experimental. O complemento utiliza a árvore de acessibilidade UI Automation disponibilizada pelo OpenCode Desktop. Alterações na estrutura da aplicação podem exigir adaptações.

A navegação atualiza a cronologia por solicitação quando o utilizador chega ao último elemento disponível e continua a avançar. Esta atualização permite recolher novos passos e resultados de atividades em curso, sem sondagem periódica. A deteção automática enquanto a navegação está parada não é garantida nesta versão.

A compilação do código e a integridade do pacote foram verificadas. Isso não substitui testes em diferentes versões do OpenCode e do NVDA.

## Instalação

1. Obtém o ficheiro `.nvda-addon` na secção Releases do repositório.
2. Abre o ficheiro com o NVDA.
3. Confirma a instalação e reinicia o NVDA, se solicitado.

## Código-fonte e contribuições

O código-fonte e as versões a partir da 1.18 são distribuídos ao abrigo da GNU General Public License, versão 2 ou, à escolha de quem recebe o código, qualquer versão posterior (GPL-2.0-or-later).

Podes utilizar, estudar, modificar e redistribuir o projeto, incluindo comercialmente, desde que cumpras as condições da GPL: preservar os avisos de autoria e licença, indicar as alterações feitas e disponibilizar o código-fonte correspondente sob a mesma licença quando redistribuíres versões modificadas. A autoria original deve continuar atribuída a Jorge Amaral; alterações de terceiros não devem ser apresentadas como trabalho do autor original.

A versão 1.17 e versões anteriores foram publicadas sob MIT. A alteração de licença aplica-se ao código e às novas versões a partir da 1.18; não altera retroativamente os termos das versões anteriormente distribuídas.

Consulta o ficheiro [LICENSE](LICENSE) para conhecer os termos completos da GPL-2.0-or-later.

## Estrutura

- `addon/appModules/opencode-desktop.py`: código do complemento.
- `addon/manifest.ini`: metadados e versão do complemento.
- `addon/doc/`: documentação em português, inglês e espanhol.
- `tools/build_addon.py`: script para gerar e validar o pacote NVDA.

## Compilar o pacote

Requer Python 3.

Na pasta principal do repositório, executa:

```powershell
python tools/build_addon.py
```

O pacote será criado na pasta `dist`.

## Autor

Copyright (c) 2026 Jorge Amaral.
