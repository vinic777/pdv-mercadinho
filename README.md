# PDV Mercadinho

Sistema de **ponto de venda (PDV) para mercadinho** com visual clássico de DOS: tela azul, menus em modo texto, atalhos nas teclas F e suporte a mouse. Feito em Python, com banco de dados SQLite num arquivo só. Roda no Windows, no Linux e no macOS.

```
  ____  ______     __
 |  _ \|  _ \ \   / /
 | |_) | | | \ \ / /
 |  __/| |_| |\ V /
 |_|   |____/  \_/
 M E R C A D I N H O
```

## Funcionalidades

**Frente de caixa**
- Leitor de código de barras (EAN) e código interno
- `3*código` para lançar várias unidades de uma vez
- Produtos pesáveis (KG) e leitura de etiqueta de balança (EAN-13 com preço ou peso)
- Busca de produto pelo nome, consulta de preço
- Desconto por item ou na venda, com limite para o operador
- Cancelamento de item e de venda, com senha do gerente
- Pagamento misto: dinheiro (com troco), PIX, débito, crédito, vale-alimentação e fiado
- Cupom não fiscal, salvo em arquivo e enviado à impressora (comum ou térmica ESC/POS)

**Caixa**
- Abertura com fundo de troco, sangria e suprimento
- Leitura X (parcial) e fechamento com conferência de sobra ou falta
- Consulta de vendas do dia, 2ª via e cancelamento com estorno de estoque

**Gestão**
- Produtos: cadastro, importação e exportação em CSV
- Estoque: entrada de mercadoria, ajuste de inventário, perdas e estoque baixo
- Clientes e fiado: limite de crédito, recebimento e extrato
- Fornecedores e contas a pagar
- Relatórios: vendas por dia, produto (curva ABC e margem), operador e forma de pagamento; valor do estoque; fiado em aberto. Todos exportam para Excel.
- Usuários com três níveis (operador, gerente, admin) e log de auditoria
- Backup automático diário

## Como usar

### Windows
1. Instale o [Python](https://www.python.org/downloads/) **3.12, 3.13 ou 3.14**, marcando a opção *Add python.exe to PATH*. O 3.15 ainda não tem o componente de tela `windows-curses`.
2. Baixe este repositório (botão **Code → Download ZIP**) e descompacte.
3. Dê dois cliques em **`iniciar.bat`**. Na primeira vez ele instala o `windows-curses` sozinho.

### Linux / macOS
```bash
python3 pdv.py
```
Use um terminal de pelo menos 80×24.

**Primeiro acesso:** usuário `admin`, senha `admin`. Troque a senha logo em seguida, no menu **S**.

Para testar rápido, importe os produtos de exemplo: menu **3 → F5** e escolha `produtos_exemplo.csv`.

O manual completo está em [`LEIA-ME.txt`](LEIA-ME.txt).

## Teclas da frente de caixa

| Tecla | Ação |
|---|---|
| ENTER | Lança o código digitado |
| F2 | Consulta preço |
| F3 | Busca produto pelo nome |
| F4 | Quantidade do próximo item |
| F5 / F6 | Desconto / cancelamento de item |
| F7 | Desconto na venda |
| F8 | Informa o cliente |
| F10 | Finaliza e recebe o pagamento |
| ESC | Cancela a venda / volta ao menu |

O mouse também funciona: clique nos menus, nas listas (duplo clique abre) e nos atalhos das barras de baixo.

## Arquivos gerados

| Arquivo / pasta | Conteúdo |
|---|---|
| `pdv.db` | Banco de dados (produtos, vendas, caixa, clientes...) |
| `cupons/` | Cupons, fechamentos de caixa e comprovantes |
| `relatorios/` | Planilhas exportadas |
| `backups/` | Backups automáticos diários |

Esses arquivos ficam fora do repositório (`.gitignore`), porque guardam os dados da loja.

## Aviso

Este sistema emite **cupom não fiscal**. A emissão de NFC-e/SAT exige certificado digital, credenciamento na SEFAZ e um emissor homologado, que não estão incluídos.
