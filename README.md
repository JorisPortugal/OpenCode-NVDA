# OpenCode NVDA

Complemento experimental para melhorar a utilização do OpenCode Desktop com o leitor de ecrã NVDA.

- Autor e responsável pelo projeto: Jorge Amaral.
- Versão: 1.17.
- Idioma principal: português europeu.
- Documentação adicional: inglês e espanhol.

## Funcionalidades

- Alt+1: entra na cronologia e começa pelo primeiro elemento atualmente visível.
- Alt+2: desloca a cronologia até à resposta mais recente e coloca o foco no botão «Copiar resposta».
- Alt+3: coloca o foco no campo de escrita do OpenCode.
- Setas para cima e para baixo: percorrem os elementos da cronologia.
- Espaço: expande ou recolhe a atividade selecionada.
- Shift+Tab: mantém o comportamento normal do NVDA e do OpenCode; não é intercetado pelo complemento.
- NVDA+Ctrl+F12: cria um ficheiro de diagnóstico.

Quando o foco está no campo de escrita, as setas mantêm o comportamento normal do OpenCode, incluindo a navegação pelo histórico de prompts.

## Estado e limitações

Esta versão é experimental. O complemento utiliza a árvore de acessibilidade UI Automation disponibilizada pelo OpenCode Desktop. Alterações na estrutura da aplicação podem exigir adaptações.

A navegação tenta carregar conteúdo adicional quando o utilizador se aproxima dos limites do conteúdo disponível. A deteção automática de novas respostas enquanto a navegação está parada não é garantida nesta versão.

A compilação do código e a integridade do pacote foram verificadas. Isso não substitui testes em diferentes versões do OpenCode e do NVDA.

## Instalação

1. Obtém o ficheiro `.nvda-addon` na secção Releases do repositório.
2. Abre o ficheiro com o NVDA.
3. Confirma a instalação e reinicia o NVDA, se solicitado.

## Código-fonte e contribuições

O código-fonte é disponibilizado para consulta, utilização e modificação ao abrigo da licença MIT.

Qualquer pessoa pode utilizar, modificar e redistribuir o projeto, desde que mantenha o aviso de direitos de autor de Jorge Amaral e inclua uma cópia da licença MIT, conforme os termos dessa licença. Para respeitar claramente o trabalho do autor original, recomenda-se também identificar as modificações efetuadas e não atribuir a Jorge Amaral alterações que não tenha realizado ou aprovado.

Consulta o ficheiro [LICENSE](LICENSE) para conhecer os termos completos.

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
