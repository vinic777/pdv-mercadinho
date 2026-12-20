#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
==============================================================================
  PDV MERCADINHO  -  Sistema de Ponto de Venda em modo texto (estilo DOS)
==============================================================================
  Requisitos : Python 3.8+  |  Banco de dados SQLite (arquivo pdv.db)
  Windows    : pip install windows-curses   (o iniciar.bat faz isso sozinho)
  1o acesso  : usuario  admin   /  senha  admin   (troque logo em seguida!)
==============================================================================
"""
import os
import sys

os.environ.setdefault("ESCDELAY", "25")

try:
    import curses
except ImportError:
    print("Biblioteca 'curses' nao encontrada.")
    print("No Windows, instale com:  pip install windows-curses")
    input("Tecle ENTER para sair...")
    sys.exit(1)

import re
import time
import sqlite3
import hashlib
import secrets
import csv
import locale
import unicodedata
import textwrap
import subprocess
import traceback
import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

VERSAO = "1.1"
BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "pdv.db")
DIR_CUPONS = os.path.join(BASE, "cupons")
DIR_RELAT = os.path.join(BASE, "relatorios")
DIR_BACKUP = os.path.join(BASE, "backups")

FORMAS = [
    ("DIN", "Dinheiro"),
    ("PIX", "PIX"),
    ("DEB", "Cartão de Débito"),
    ("CRE", "Cartão de Crédito"),
    ("VAL", "Vale-Alimentação"),
    ("FIA", "Fiado (a prazo)"),
]
NOME_FORMA = dict(FORMAS)
NIVEIS = ("admin", "gerente", "operador")

CONFIG_PADRAO = {
    "loja_nome": "MERCADINHO MODELO",
    "loja_cnpj": "",
    "loja_endereco": "",
    "loja_telefone": "",
    "cupom_rodape": "OBRIGADO PELA PREFERENCIA! VOLTE SEMPRE!",
    "impressora": "",            # vazio = so salva | PADRAO = impressora do Windows | LPT1, \\PC\IMPRESSORA ...
    "cortar_papel": "N",
    "desconto_max": "5",          # % que o operador pode dar sem senha do gerente
    "cancelar_exige_gerente": "S",
    "bloquear_estoque_negativo": "N",
    "balanca_prefixo": "2",
    "balanca_digitos_codigo": "4",
    "balanca_tipo": "preco",      # preco | peso
}

# =============================================================================
#  UTILIDADES
# =============================================================================


def agora():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def fmt_moeda(c, rs=True):
    c = int(c or 0)
    s = f"{abs(c) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    s = ("-" if c < 0 else "") + s
    return "R$ " + s if rs else s


def _dec(s, rotulo):
    s = (s or "").strip().upper().replace("R$", "").replace(" ", "")
    if not s:
        return Decimal(0)
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ValueError(f"{rotulo} inválido: {s}")


def ler_moeda(s):
    return int((_dec(s, "Valor") * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ler_qtd(s):
    return float(_dec(s, "Quantidade").quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def fmt_qtd(q, un="UN"):
    q = float(q or 0)
    if un == "KG" or abs(q - round(q)) > 1e-9:
        return f"{q:.3f}".replace(".", ",")
    return str(int(round(q)))


def ler_data(s):
    s = (s or "").strip()
    for f in ("%d/%m/%Y", "%d/%m/%y", "%d%m%Y"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError(f"Data inválida (use dd/mm/aaaa): {s}")


def fmt_data(d):
    if not d:
        return ""
    if isinstance(d, str):
        return f"{d[8:10]}/{d[5:7]}/{d[0:4]}"
    return d.strftime("%d/%m/%Y")


def fmt_dh(s):
    return f"{fmt_data(s)} {s[11:16]}" if s else ""


def sem_acento(s):
    return "".join(ch for ch in unicodedata.normalize("NFKD", str(s))
                   if not unicodedata.combining(ch)).lower()


def tira_acento(s):
    return "".join(ch for ch in unicodedata.normalize("NFKD", str(s))
                   if not unicodedata.combining(ch))


def valor_item(qtd, preco):
    return int((Decimal(str(qtd)) * int(preco)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def hash_senha(senha, sal=None):
    sal = sal or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal.encode(), 100_000).hex()
    return f"{sal}${h}"


def confere_senha(senha, guardado):
    try:
        sal, _ = guardado.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(hash_senha(senha, sal), guardado)


def fmt_linha(vals, colunas):
    partes = []
    for v, (_, lg, al) in zip(vals, colunas):
        s = str(v)[:lg]
        partes.append(s.rjust(lg) if al == "d" else s.ljust(lg))
    return " ".join(partes)


def pct(x):
    return f"{x:.1f}%".replace(".", ",")


def tecla_em(texto, x):
    """Atalho (F1..F12, ESC, ENTER, INS, DEL) escrito no trecho do rodape clicado na coluna x."""
    for m in re.finditer(r"\S+(?: \S+)*", texto or ""):
        if m.start() <= x < m.end():
            for parte in re.split(r"[/:]", m.group().split()[0]):
                p = parte.upper().strip("[]()")
                if re.fullmatch(r"F([1-9]|1[0-2])", p) or p in ("ESC", "ENTER", "INS", "DEL"):
                    return p
            return None
    return None


def linha_valor(rotulo, valor, larg=40):
    return rotulo + str(valor).rjust(max(1, larg - len(rotulo)))


# =============================================================================
#  BANCO DE DADOS E REGRAS DE NEGOCIO
# =============================================================================

SCHEMA = """
CREATE TABLE IF NOT EXISTS config(chave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS usuarios(
    id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, login TEXT NOT NULL UNIQUE,
    senha TEXT NOT NULL, nivel TEXT NOT NULL DEFAULT 'operador', ativo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS produtos(
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT NOT NULL UNIQUE, ean TEXT DEFAULT '',
    descricao TEXT NOT NULL, unidade TEXT NOT NULL DEFAULT 'UN', custo INTEGER NOT NULL DEFAULT 0,
    preco INTEGER NOT NULL DEFAULT 0, estoque REAL NOT NULL DEFAULT 0,
    estoque_min REAL NOT NULL DEFAULT 0, ativo INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_prod_ean ON produtos(ean);
CREATE TABLE IF NOT EXISTS clientes(
    id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, cpf TEXT DEFAULT '',
    telefone TEXT DEFAULT '', endereco TEXT DEFAULT '', limite INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS fornecedores(
    id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, cnpj TEXT DEFAULT '',
    telefone TEXT DEFAULT '', contato TEXT DEFAULT '', ativo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS caixas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    aberto_em TEXT NOT NULL, fundo INTEGER NOT NULL DEFAULT 0, fechado_em TEXT, informado INTEGER,
    status TEXT NOT NULL DEFAULT 'ABERTO');
CREATE TABLE IF NOT EXISTS mov_caixa(
    id INTEGER PRIMARY KEY AUTOINCREMENT, caixa_id INTEGER NOT NULL REFERENCES caixas(id),
    tipo TEXT NOT NULL, valor INTEGER NOT NULL, motivo TEXT DEFAULT '', usuario_id INTEGER,
    data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vendas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, caixa_id INTEGER REFERENCES caixas(id),
    usuario_id INTEGER REFERENCES usuarios(id), cliente_id INTEGER REFERENCES clientes(id),
    data TEXT NOT NULL, subtotal INTEGER NOT NULL, desconto INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL, status TEXT NOT NULL, cancelado_por INTEGER, motivo_cancel TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_vendas_data ON vendas(data);
CREATE TABLE IF NOT EXISTS venda_itens(
    id INTEGER PRIMARY KEY AUTOINCREMENT, venda_id INTEGER NOT NULL REFERENCES vendas(id),
    produto_id INTEGER REFERENCES produtos(id), codigo TEXT, descricao TEXT, un TEXT,
    qtd REAL NOT NULL, preco INTEGER NOT NULL, desconto INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL, custo INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS venda_pag(
    id INTEGER PRIMARY KEY AUTOINCREMENT, venda_id INTEGER NOT NULL REFERENCES vendas(id),
    forma TEXT NOT NULL, valor INTEGER NOT NULL, troco INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS receber(
    id INTEGER PRIMARY KEY AUTOINCREMENT, cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    venda_id INTEGER REFERENCES vendas(id), valor INTEGER NOT NULL, saldo INTEGER NOT NULL,
    data TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ABERTO');
CREATE TABLE IF NOT EXISTS recebimentos(
    id INTEGER PRIMARY KEY AUTOINCREMENT, cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    valor INTEGER NOT NULL, forma TEXT NOT NULL, data TEXT NOT NULL, usuario_id INTEGER,
    caixa_id INTEGER);
CREATE TABLE IF NOT EXISTS pagar(
    id INTEGER PRIMARY KEY AUTOINCREMENT, fornecedor_id INTEGER REFERENCES fornecedores(id),
    descricao TEXT NOT NULL, valor INTEGER NOT NULL, vencimento TEXT NOT NULL, pago_em TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTO');
CREATE TABLE IF NOT EXISTS mov_estoque(
    id INTEGER PRIMARY KEY AUTOINCREMENT, produto_id INTEGER NOT NULL REFERENCES produtos(id),
    tipo TEXT NOT NULL, qtd REAL NOT NULL, custo INTEGER DEFAULT 0, obs TEXT DEFAULT '',
    usuario_id INTEGER, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log(
    id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL, usuario_id INTEGER,
    acao TEXT, detalhe TEXT);
"""


class Banco:
    def __init__(self, caminho=DB_PATH):
        self.caminho = caminho
        self.c = sqlite3.connect(caminho)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA foreign_keys=ON")
        self.c.executescript(SCHEMA)
        if not self.q1("SELECT id FROM usuarios LIMIT 1"):
            self.x("INSERT INTO usuarios(nome,login,senha,nivel) VALUES(?,?,?,?)",
                   ("Administrador", "admin", hash_senha("admin"), "admin"))
        for k, v in CONFIG_PADRAO.items():
            self.x("INSERT OR IGNORE INTO config(chave,valor) VALUES(?,?)", (k, v))
        self.c.commit()

    # --- atalhos SQL
    def q(self, sql, a=()):
        return self.c.execute(sql, a).fetchall()

    def q1(self, sql, a=()):
        return self.c.execute(sql, a).fetchone()

    def x(self, sql, a=()):
        return self.c.execute(sql, a).lastrowid

    def commit(self):
        self.c.commit()

    def cfg(self, k):
        r = self.q1("SELECT valor FROM config WHERE chave=?", (k,))
        return r["valor"] if r else CONFIG_PADRAO.get(k, "")

    def set_cfg(self, k, v):
        self.x("INSERT OR REPLACE INTO config(chave,valor) VALUES(?,?)", (k, str(v)))
        self.commit()

    def log(self, uid, acao, det=""):
        self.x("INSERT INTO log(data,usuario_id,acao,detalhe) VALUES(?,?,?,?)", (agora(), uid, acao, det))
        self.commit()

    # --- usuarios
    def login(self, login, senha):
        u = self.q1("SELECT * FROM usuarios WHERE login=? AND ativo=1", ((login or "").strip().lower(),))
        if u and confere_senha(senha or "", u["senha"]):
            return u
        return None

    def nome_usuario(self, uid):
        r = self.q1("SELECT nome FROM usuarios WHERE id=?", (uid,))
        return r["nome"] if r else "-"

    # --- produtos
    def produto_por_codigo(self, cod):
        cod = (cod or "").strip()
        if not cod:
            return None
        return self.q1("SELECT * FROM produtos WHERE ativo=1 AND (codigo=? OR (ean<>'' AND ean=?))", (cod, cod))

    def ler_codigo(self, cod):
        """Retorna (produto, qtd_balanca, total_fixo). Trata etiquetas de balanca."""
        p = self.produto_por_codigo(cod)
        if p:
            return p, None, None
        pref = self.cfg("balanca_prefixo") or "2"
        if len(cod) == 13 and cod.isdigit() and cod.startswith(pref):
            try:
                n = int(self.cfg("balanca_digitos_codigo") or 4)
            except ValueError:
                n = 4
            L = len(pref)
            parte = cod[L:L + n]
            valor = int(cod[L + n:12] or 0)
            p = self.q1("SELECT * FROM produtos WHERE ativo=1 AND (codigo=? OR "
                        "(ltrim(codigo,'0')=? AND ltrim(codigo,'0')<>''))", (parte, parte.lstrip("0")))
            if p:
                if self.cfg("balanca_tipo") == "peso":
                    return p, valor / 1000.0, None
                if p["preco"] > 0:
                    return p, round(valor / p["preco"], 3), valor
                return p, 1.0, valor
        return None, None, None

    def proximo_codigo(self):
        r = self.q1("SELECT MAX(CAST(codigo AS INTEGER)) m FROM produtos WHERE codigo GLOB '[0-9]*' "
                    "AND length(codigo)<=8")
        return str((r["m"] or 0) + 1)

    def mov_estoque(self, pid, tipo, qtd, custo, obs, uid):
        with self.c:
            self.x("UPDATE produtos SET estoque=ROUND(estoque+?,3) WHERE id=?", (qtd, pid))
            self.x("INSERT INTO mov_estoque(produto_id,tipo,qtd,custo,obs,usuario_id,data) VALUES(?,?,?,?,?,?,?)",
                   (pid, tipo, qtd, custo, obs, uid, agora()))

    # --- caixa
    def caixa_aberto(self, uid):
        return self.q1("SELECT * FROM caixas WHERE usuario_id=? AND status='ABERTO' ORDER BY id DESC LIMIT 1",
                       (uid,))

    def abrir_caixa(self, uid, fundo):
        cid = self.x("INSERT INTO caixas(usuario_id,aberto_em,fundo,status) VALUES(?,?,?,'ABERTO')",
                     (uid, agora(), fundo))
        self.commit()
        self.log(uid, "ABRIR CAIXA", f"caixa {cid} fundo {fmt_moeda(fundo)}")
        return cid

    def mov_caixa(self, caixa_id, tipo, valor, motivo, uid):
        self.x("INSERT INTO mov_caixa(caixa_id,tipo,valor,motivo,usuario_id,data) VALUES(?,?,?,?,?,?)",
               (caixa_id, tipo, valor, motivo, uid, agora()))
        self.commit()
        self.log(uid, tipo, f"caixa {caixa_id} {fmt_moeda(valor)} {motivo}")

    def resumo_caixa(self, caixa_id):
        cx = self.q1("SELECT * FROM caixas WHERE id=?", (caixa_id,))
        r = {"caixa": cx, "fundo": cx["fundo"]}
        formas = {f: 0 for f, _ in FORMAS}
        for row in self.q("SELECT p.forma, SUM(p.valor-p.troco) v FROM venda_pag p JOIN vendas v "
                          "ON v.id=p.venda_id WHERE v.caixa_id=? AND v.status='FINALIZADA' GROUP BY p.forma",
                          (caixa_id,)):
            formas[row["forma"]] = row["v"] or 0
        r["formas"] = formas
        rv = self.q1("SELECT COUNT(*) n, COALESCE(SUM(total),0) t, COALESCE(SUM(desconto),0) d FROM vendas "
                     "WHERE caixa_id=? AND status='FINALIZADA'", (caixa_id,))
        r["qtd_vendas"], r["total_vendas"], r["descontos"] = rv["n"], rv["t"], rv["d"]
        r["canceladas"] = self.q1("SELECT COUNT(*) n FROM vendas WHERE caixa_id=? AND status='CANCELADA'",
                                  (caixa_id,))["n"]
        r["suprimentos"] = self.q1("SELECT COALESCE(SUM(valor),0) v FROM mov_caixa WHERE caixa_id=? AND "
                                   "tipo='SUPRIMENTO'", (caixa_id,))["v"]
        r["sangrias"] = self.q1("SELECT COALESCE(SUM(valor),0) v FROM mov_caixa WHERE caixa_id=? AND "
                                "tipo='SANGRIA'", (caixa_id,))["v"]
        r["recebimentos"] = {row["forma"]: row["v"] for row in
                             self.q("SELECT forma, SUM(valor) v FROM recebimentos WHERE caixa_id=? GROUP BY forma",
                                    (caixa_id,))}
        r["esperado"] = (r["fundo"] + r["suprimentos"] - r["sangrias"] + formas["DIN"]
                         + r["recebimentos"].get("DIN", 0))
        return r

    def fechar_caixa(self, caixa_id, informado, uid):
        self.x("UPDATE caixas SET fechado_em=?, informado=?, status='FECHADO' WHERE id=?",
               (agora(), informado, caixa_id))
        self.commit()
        self.log(uid, "FECHAR CAIXA", f"caixa {caixa_id} informado {fmt_moeda(informado)}")

    def texto_resumo_caixa(self, caixa_id):
        r = self.resumo_caixa(caixa_id)
        cx = r["caixa"]
        L = []
        L.append(self.cfg("loja_nome").center(40))
        L.append("-" * 40)
        titulo = "FECHAMENTO DE CAIXA" if cx["status"] == "FECHADO" else "LEITURA PARCIAL (X)"
        L.append(titulo.center(40))
        L.append(f"Caixa nº {cx['id']:06d}")
        L.append(f"Operador : {self.nome_usuario(cx['usuario_id'])}")
        L.append(f"Abertura : {fmt_dh(cx['aberto_em'])}")
        if cx["fechado_em"]:
            L.append(f"Fechamento: {fmt_dh(cx['fechado_em'])}")
        L.append(f"Emitido em: {fmt_dh(agora())}")
        L.append("-" * 40)
        L.append(linha_valor("Vendas finalizadas", r["qtd_vendas"]))
        L.append(linha_valor("Vendas canceladas", r["canceladas"]))
        L.append(linha_valor("Descontos concedidos", fmt_moeda(r["descontos"])))
        L.append(linha_valor("TOTAL VENDIDO", fmt_moeda(r["total_vendas"])))
        L.append("")
        L.append("--- VENDAS POR FORMA DE PAGAMENTO ---")
        for f, nome in FORMAS:
            L.append(linha_valor(nome, fmt_moeda(r["formas"][f])))
        if r["recebimentos"]:
            L.append("")
            L.append("--- RECEBIMENTOS DE FIADO ---")
            for f, v in r["recebimentos"].items():
                L.append(linha_valor(NOME_FORMA.get(f, f), fmt_moeda(v)))
        L.append("")
        L.append("--- DINHEIRO NA GAVETA ---")
        L.append(linha_valor("(+) Fundo de troco", fmt_moeda(r["fundo"])))
        L.append(linha_valor("(+) Vendas em dinheiro", fmt_moeda(r["formas"]["DIN"])))
        L.append(linha_valor("(+) Fiado recebido em dinheiro", fmt_moeda(r["recebimentos"].get("DIN", 0))))
        L.append(linha_valor("(+) Suprimentos", fmt_moeda(r["suprimentos"])))
        L.append(linha_valor("(-) Sangrias", fmt_moeda(r["sangrias"])))
        L.append(linha_valor("(=) DINHEIRO ESPERADO", fmt_moeda(r["esperado"])))
        if cx["informado"] is not None:
            dif = cx["informado"] - r["esperado"]
            L.append(linha_valor("Dinheiro contado", fmt_moeda(cx["informado"])))
            L.append(linha_valor("DIFERENÇA " + ("(SOBRA)" if dif > 0 else "(FALTA)" if dif < 0 else ""),
                                 fmt_moeda(dif)))
        movs = self.q("SELECT * FROM mov_caixa WHERE caixa_id=? ORDER BY id", (caixa_id,))
        if movs:
            L.append("")
            L.append("--- SANGRIAS / SUPRIMENTOS ---")
            for m in movs:
                L.append(linha_valor(f"{m['data'][11:16]} {m['tipo'][:10]} {m['motivo'][:12]}",
                                     fmt_moeda(m["valor"])))
        L.append("")
        L.append("_" * 40)
        L.append("Assinatura do operador".center(40))
        return "\n".join(L)

    # --- vendas
    def finalizar_venda(self, caixa_id, uid, cliente_id, itens, desconto, pagamentos):
        ativos = [i for i in itens if not i["cancelado"]]
        subtotal = sum(i["total"] for i in ativos)
        total = subtotal - desconto
        with self.c:
            vid = self.x("INSERT INTO vendas(caixa_id,usuario_id,cliente_id,data,subtotal,desconto,total,status) "
                         "VALUES(?,?,?,?,?,?,?,'FINALIZADA')",
                         (caixa_id, uid, cliente_id, agora(), subtotal, desconto, total))
            for i in ativos:
                self.x("INSERT INTO venda_itens(venda_id,produto_id,codigo,descricao,un,qtd,preco,desconto,total,custo)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (vid, i["pid"], i["codigo"], i["desc"], i["un"], i["qtd"], i["preco"], i["desconto"],
                        i["total"], i["custo"]))
                self.x("UPDATE produtos SET estoque=ROUND(estoque-?,3) WHERE id=?", (i["qtd"], i["pid"]))
                self.x("INSERT INTO mov_estoque(produto_id,tipo,qtd,custo,obs,usuario_id,data) VALUES(?,?,?,?,?,?,?)",
                       (i["pid"], "VENDA", -i["qtd"], i["custo"], f"Venda {vid}", uid, agora()))
            for forma, valor, troco in pagamentos:
                self.x("INSERT INTO venda_pag(venda_id,forma,valor,troco) VALUES(?,?,?,?)", (vid, forma, valor, troco))
                if forma == "FIA":
                    if not cliente_id:
                        raise ValueError("Venda fiado exige cliente.")
                    self.x("INSERT INTO receber(cliente_id,venda_id,valor,saldo,data,status) "
                           "VALUES(?,?,?,?,?,'ABERTO')", (cliente_id, vid, valor, valor, agora()))
        self.log(uid, "VENDA", f"venda {vid} total {fmt_moeda(total)}")
        return vid

    def cancelar_venda(self, vid, uid, motivo):
        v = self.q1("SELECT * FROM vendas WHERE id=?", (vid,))
        if not v or v["status"] != "FINALIZADA":
            raise ValueError("Venda não encontrada ou já cancelada.")
        for r in self.q("SELECT * FROM receber WHERE venda_id=?", (vid,)):
            if r["saldo"] < r["valor"]:
                raise ValueError("O fiado desta venda já recebeu pagamentos.\nNão é possível cancelar.")
        with self.c:
            self.x("UPDATE vendas SET status='CANCELADA', cancelado_por=?, motivo_cancel=? WHERE id=?",
                   (uid, motivo, vid))
            for i in self.q("SELECT * FROM venda_itens WHERE venda_id=?", (vid,)):
                self.x("UPDATE produtos SET estoque=ROUND(estoque+?,3) WHERE id=?", (i["qtd"], i["produto_id"]))
                self.x("INSERT INTO mov_estoque(produto_id,tipo,qtd,custo,obs,usuario_id,data) VALUES(?,?,?,?,?,?,?)",
                       (i["produto_id"], "ESTORNO", i["qtd"], i["custo"], f"Cancelamento venda {vid}", uid, agora()))
            self.x("DELETE FROM receber WHERE venda_id=?", (vid,))
        self.log(uid, "CANCELAR VENDA", f"venda {vid} motivo: {motivo}")

    def texto_cupom(self, vid):
        v = self.q1("SELECT * FROM vendas WHERE id=?", (vid,))
        itens = self.q("SELECT * FROM venda_itens WHERE venda_id=? ORDER BY id", (vid,))
        pags = self.q("SELECT * FROM venda_pag WHERE venda_id=? ORDER BY id", (vid,))
        W = 40
        L = [self.cfg("loja_nome")[:W].center(W)]
        for k in ("loja_cnpj", "loja_endereco", "loja_telefone"):
            val = self.cfg(k)
            if val:
                pre = "CNPJ: " if k == "loja_cnpj" else "Tel: " if k == "loja_telefone" else ""
                for t in textwrap.wrap(pre + val, W):
                    L.append(t.center(W))
        L.append("-" * W)
        L.append("CUPOM NÃO FISCAL".center(W))
        L.append(linha_valor(f"Venda nº {vid:06d}", fmt_dh(v["data"]), W))
        L.append("-" * W)
        L.append("ITEM DESCRIÇÃO")
        L.append("     QTD x UNITÁRIO                VALOR")
        L.append("-" * W)
        for n, it in enumerate(itens, 1):
            L.append(f"{n:03d} {it['descricao'][:W - 4]}")
            esq = f"     {fmt_qtd(it['qtd'], it['un'])} {it['un']} x {fmt_moeda(it['preco'], False)}"
            L.append(linha_valor(esq, fmt_moeda(it["total"] + it["desconto"], False), W))
            if it["desconto"]:
                L.append(linha_valor("     desconto", "-" + fmt_moeda(it["desconto"], False), W))
        L.append("-" * W)
        L.append(linha_valor(f"QTD. ITENS: {len(itens)}", "", W))
        L.append(linha_valor("SUBTOTAL", fmt_moeda(v["subtotal"]), W))
        if v["desconto"]:
            L.append(linha_valor("DESCONTO", "-" + fmt_moeda(v["desconto"]), W))
        L.append(linha_valor("TOTAL A PAGAR", fmt_moeda(v["total"]), W))
        L.append("")
        troco = 0
        for p in pags:
            L.append(linha_valor(NOME_FORMA.get(p["forma"], p["forma"]), fmt_moeda(p["valor"]), W))
            troco += p["troco"]
        if troco:
            L.append(linha_valor("TROCO", fmt_moeda(troco), W))
        L.append("-" * W)
        if v["cliente_id"]:
            c = self.q1("SELECT nome, cpf FROM clientes WHERE id=?", (v["cliente_id"],))
            if c:
                L.append(f"Cliente: {c['nome'][:31]}")
                if c["cpf"]:
                    L.append(f"CPF: {c['cpf']}")
        L.append(f"Operador: {self.nome_usuario(v['usuario_id'])[:30]}")
        if any(p["forma"] == "FIA" for p in pags):
            L.append("")
            L.append("Reconheço a dívida acima (fiado).")
            L.append("")
            L.append("_" * W)
            L.append("Assinatura do cliente".center(W))
        if v["status"] == "CANCELADA":
            L.append("")
            L.append("*** VENDA CANCELADA ***".center(W))
        L.append("")
        for t in textwrap.wrap(self.cfg("cupom_rodape"), W):
            L.append(t.center(W))
        return "\n".join(L)

    # --- fiado
    def saldo_cliente(self, cid):
        return self.q1("SELECT COALESCE(SUM(saldo),0) s FROM receber WHERE cliente_id=? AND status='ABERTO'",
                       (cid,))["s"]

    def receber_cliente(self, cid, valor, forma, uid, caixa_id):
        saldo = self.saldo_cliente(cid)
        if valor <= 0:
            raise ValueError("Valor deve ser maior que zero.")
        if valor > saldo:
            raise ValueError(f"Valor maior que o saldo devedor ({fmt_moeda(saldo)}).")
        with self.c:
            rid = self.x("INSERT INTO recebimentos(cliente_id,valor,forma,data,usuario_id,caixa_id) "
                         "VALUES(?,?,?,?,?,?)", (cid, valor, forma, agora(), uid, caixa_id))
            resta = valor
            for r in self.q("SELECT * FROM receber WHERE cliente_id=? AND status='ABERTO' ORDER BY data,id", (cid,)):
                if resta <= 0:
                    break
                abat = min(resta, r["saldo"])
                novo = r["saldo"] - abat
                self.x("UPDATE receber SET saldo=?, status=? WHERE id=?", (novo, "PAGO" if novo == 0 else "ABERTO",
                                                                           r["id"]))
                resta -= abat
        self.log(uid, "RECEBER FIADO", f"cliente {cid} {fmt_moeda(valor)} {forma}")
        return rid

    # --- backup
    def backup(self, auto=False):
        os.makedirs(DIR_BACKUP, exist_ok=True)
        agora_ = dt.datetime.now()
        nome = f"pdv_{agora_:%Y%m%d}.db" if auto else f"pdv_{agora_:%Y%m%d_%H%M%S}.db"
        dest = os.path.join(DIR_BACKUP, nome)
        if auto and os.path.exists(dest):
            return None
        b = sqlite3.connect(dest)
        self.c.backup(b)
        b.close()
        autos = sorted(f for f in os.listdir(DIR_BACKUP) if f.startswith("pdv_") and f.endswith(".db")
                       and len(f) == 15)
        for f in autos[:-30]:
            try:
                os.remove(os.path.join(DIR_BACKUP, f))
            except OSError:
                pass
        return dest


# =============================================================================
#  IMPRESSAO
# =============================================================================


def salvar_imprimir(db, texto, subpasta, nome):
    pasta = os.path.join(DIR_CUPONS, subpasta)
    os.makedirs(pasta, exist_ok=True)
    caminho = os.path.join(pasta, nome)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(texto + "\n")
    destino = (db.cfg("impressora") or "").strip()
    erro = None
    if destino:
        try:
            if destino.upper() == "PADRAO":
                if os.name == "nt":
                    os.startfile(caminho, "print")  # type: ignore[attr-defined]
                else:
                    subprocess.run(["lp", caminho], check=True, capture_output=True)
            else:
                dados = tira_acento(texto).encode("ascii", "replace") + b"\n\n\n\n\n"
                if db.cfg("cortar_papel") == "S":
                    dados += b"\x1dV\x01"
                with open(destino, "wb") as f:
                    f.write(dados)
        except Exception as e:  # noqa: BLE001
            erro = str(e)
    return caminho, erro


# =============================================================================
#  INTERFACE (curses)
# =============================================================================

LOGO = [
    r"  ____  ______     __",
    r" |  _ \|  _ \ \   / /",
    r" | |_) | | | \ \ / / ",
    r" |  __/| |_| |\ V /  ",
    r" |_|   |____/  \_/   ",
]


class Tela:
    def __init__(self, scr, db):
        self.scr = scr
        self.db = db
        self.user = None
        self.v = None
        curses.start_color()
        pares = {
            "N": (curses.COLOR_WHITE, curses.COLOR_BLUE),
            "BAR": (curses.COLOR_BLACK, curses.COLOR_WHITE),
            "SEL": (curses.COLOR_BLACK, curses.COLOR_CYAN),
            "HL": (curses.COLOR_YELLOW, curses.COLOR_BLUE),
            "ERR": (curses.COLOR_WHITE, curses.COLOR_RED),
            "IN": (curses.COLOR_WHITE, curses.COLOR_BLACK),
            "TOTAL": (curses.COLOR_GREEN, curses.COLOR_BLACK),
            "DLG": (curses.COLOR_BLACK, curses.COLOR_WHITE),
            "DIM": (curses.COLOR_CYAN, curses.COLOR_BLUE),
        }
        self.A = {}
        for n, (nome, (fg, bg)) in enumerate(pares.items(), 1):
            curses.init_pair(n, fg, bg)
            self.A[nome] = curses.color_pair(n)
        for nome in ("HL", "ERR", "IN", "TOTAL"):
            self.A[nome] |= curses.A_BOLD
        self.A["DLGB"] = self.A["DLG"] | curses.A_BOLD
        self.A["NB"] = self.A["N"] | curses.A_BOLD
        self._cursor(0)
        scr.keypad(True)
        scr.bkgd(" ", self.A["N"])
        self.KEYS = {
            curses.KEY_ENTER: "ENTER", 459: "ENTER", curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN",
            curses.KEY_LEFT: "LEFT", curses.KEY_RIGHT: "RIGHT", curses.KEY_BACKSPACE: "BACKSPACE",
            curses.KEY_DC: "DEL", curses.KEY_IC: "INS", curses.KEY_HOME: "HOME", curses.KEY_END: "END",
            curses.KEY_PPAGE: "PGUP", curses.KEY_NPAGE: "PGDN",
        }
        # ---- mouse
        self._sujo = False
        self.mouse = (-1, -1)
        self.rod_tela = (-1, 0, "")
        self._ult_clique = (0.0, -1)
        self._viu_pressed = False
        self.B_CLIQUE = curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED
        self.B_SOBE = getattr(curses, "BUTTON4_PRESSED", 0)
        self.B_DESCE = getattr(curses, "BUTTON5_PRESSED", 0)
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
            curses.mouseinterval(0)
        except curses.error:
            pass

    # ------------------------------------------------------------ basico
    def _cursor(self, n):
        try:
            curses.curs_set(n)
        except curses.error:
            pass

    def tecla(self, win=None):
        win = win or self.scr
        while True:
            try:
                k = win.get_wch()
            except KeyboardInterrupt:
                return "ESC"
            except curses.error:
                continue
            if isinstance(k, str):
                o = ord(k)
                if k in ("\n", "\r"):
                    return "ENTER"
                if o == 27:
                    return "ESC"
                if k == "\t":
                    return "TAB"
                if o in (8, 127):
                    return "BACKSPACE"
                if o < 32:
                    continue
                return k
            if k == curses.KEY_RESIZE:
                try:
                    curses.update_lines_cols()
                except Exception:  # noqa: BLE001
                    pass
                continue
            if k == curses.KEY_MOUSE:
                ev = self._evento_mouse()
                if ev:
                    return ev
                continue
            if k in self.KEYS:
                return self.KEYS[k]
            if curses.KEY_F1 <= k <= curses.KEY_F1 + 11:
                return f"F{k - curses.KEY_F1 + 1}"

    # ------------------------------------------------------------ mouse
    def _evento_mouse(self):
        """Converte o evento do mouse em CLICK, DCLICK, WHEELUP ou WHEELDOWN (posicao em self.mouse)."""
        try:
            _, mx, my, _, b = curses.getmouse()
        except curses.error:
            return None
        self.mouse = (my, mx)
        if self.B_SOBE and b & self.B_SOBE:
            return "WHEELUP"
        if self.B_DESCE and b & self.B_DESCE:
            return "WHEELDOWN"
        if b & curses.BUTTON1_PRESSED:
            self._viu_pressed = True
        elif not (b & self.B_CLIQUE) or self._viu_pressed:
            return None  # soltura do botao / clique duplicado do mesmo toque
        agora_ = time.monotonic()
        if b & curses.BUTTON1_DOUBLE_CLICKED or (agora_ - self._ult_clique[0] < 0.5 and self._ult_clique[1] == my):
            self._ult_clique = (0.0, -1)
            return "DCLICK"
        self._ult_clique = (agora_, my)
        return "CLICK"

    def no_win(self, win):
        """Posicao do ultimo clique relativa a janela, ou None se foi fora dela."""
        y, x = self.mouse
        by, bx = win.getbegyx()
        h, w = win.getmaxyx()
        if by <= y < by + h and bx <= x < bx + w:
            return y - by, x - bx
        return None

    def rodape_tela(self):
        """Atalho clicado na barra inferior da tela (ou None)."""
        y, x = self.mouse
        ry, rx, txt = self.rod_tela
        return tecla_em(txt, x - rx) if y == ry else None

    def put(self, y, x, txt, attr=0, win=None):
        win = win or self.scr
        h, w = win.getmaxyx()
        if y < 0 or y >= h or x >= w or x < 0:
            return
        txt = str(txt)[:max(0, w - x)]
        try:
            win.addstr(y, x, txt, attr)
        except curses.error:
            pass

    def moldura(self, win, y, x, h, w, titulo=None, attr=0):
        def ch(yy, xx, c):
            try:
                win.addch(yy, xx, c, attr)
            except curses.error:
                pass
        for i in range(1, w - 1):
            ch(y, x + i, curses.ACS_HLINE)
            ch(y + h - 1, x + i, curses.ACS_HLINE)
        for j in range(1, h - 1):
            ch(y + j, x, curses.ACS_VLINE)
            ch(y + j, x + w - 1, curses.ACS_VLINE)
        ch(y, x, curses.ACS_ULCORNER)
        ch(y, x + w - 1, curses.ACS_URCORNER)
        ch(y + h - 1, x, curses.ACS_LLCORNER)
        ch(y + h - 1, x + w - 1, curses.ACS_LRCORNER)
        if titulo:
            self.put(y, x + 2, f" {titulo} "[:max(0, w - 4)], attr | curses.A_BOLD, win)

    def fundo(self, titulo, rodape=""):
        s = self.scr
        if self._sujo:          # uma janela foi fechada: repinta a tela inteira (evita restos na tela)
            s.clear()
            self._sujo = False
        else:
            s.erase()
        H, W = s.getmaxyx()
        self.put(0, 0, " " * W, self.A["BAR"])
        self.put(0, 1, f"{self.db.cfg('loja_nome')}  |  {titulo}", self.A["BAR"])
        info = (f"{self.user['nome']} ({self.user['nivel']}) | " if self.user else "") + \
            dt.datetime.now().strftime("%d/%m/%Y %H:%M")
        self.put(0, max(0, W - len(info) - 1), info, self.A["BAR"])
        self.put(H - 1, 0, " " * W, self.A["BAR"])
        self.put(H - 1, 1, rodape[:W - 2], self.A["BAR"])
        self.rod_tela = (H - 1, 1, rodape)

    def janela(self, h, w, titulo="", estilo="DLG", y=None):
        self.scr.refresh()
        H, W = self.scr.getmaxyx()
        h, w = min(h, H), min(w, W)
        yy = (H - h) // 2 if y is None else max(0, min(y, H - h))
        win = curses.newwin(h, w, yy, (W - w) // 2)
        win.keypad(True)
        win.bkgd(" ", self.A[estilo])
        win.erase()
        self.moldura(win, 0, 0, h, w, titulo, self.A[estilo])
        return win

    def fechar(self, win):
        win.erase()
        win.refresh()
        self.scr.touchwin()
        self.scr.refresh()
        self._sujo = True

    def checar_tamanho(self):
        while True:
            H, W = self.scr.getmaxyx()
            if H >= 24 and W >= 80:
                return
            self.scr.erase()
            self.put(0, 0, f"Janela pequena ({W}x{H}).")
            self.put(1, 0, "Aumente para no mínimo 80x24")
            self.put(2, 0, "e tecle algo...")
            self.scr.refresh()
            self.scr.get_wch()

    # ------------------------------------------------------------ dialogos
    def msg(self, texto, tipo="info"):
        linhas = []
        for par in str(texto).split("\n"):
            linhas += textwrap.wrap(par, 62) or [""]
        w = max(36, max(len(x) for x in linhas) + 6)
        h = len(linhas) + 5
        estilo = "ERR" if tipo == "erro" else "DLG"
        win = self.janela(h, w, "ATENÇÃO" if tipo == "erro" else "AVISO", estilo)
        for i, ln in enumerate(linhas):
            self.put(i + 2, 3, ln, 0, win)
        dica = "[ tecle ENTER ]"
        self.put(h - 2, (w - len(dica)) // 2, dica, curses.A_BOLD, win)
        if tipo == "erro":
            try:
                curses.beep()
            except curses.error:
                pass
        while self.tecla(win) not in ("ENTER", "ESC", " ", "CLICK", "DCLICK"):
            pass
        self.fechar(win)

    def sim(self, texto, padrao=False):
        linhas = []
        for par in str(texto).split("\n"):
            linhas += textwrap.wrap(par, 60) or [""]
        w = max(40, max(len(x) for x in linhas) + 6)
        h = len(linhas) + 5
        win = self.janela(h, w, "CONFIRMAÇÃO")
        for i, ln in enumerate(linhas):
            self.put(i + 2, 3, ln, 0, win)
        dica = "[S] Sim    [N] Não" + ("   (ENTER = Sim)" if padrao else "   (ENTER = Não)")
        xd = (w - len(dica)) // 2
        self.put(h - 2, xd, dica, curses.A_BOLD, win)
        xs, xn = xd + dica.index("[S]"), xd + dica.index("[N]")
        while True:
            k = self.tecla(win)
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel and rel[0] == h - 2:
                    if xs <= rel[1] < xn:
                        k = "S"
                    elif xn <= rel[1] < xn + 7:
                        k = "N"
            if k in ("s", "S"):
                r = True
                break
            if k in ("n", "N", "ESC"):
                r = False
                break
            if k == "ENTER":
                r = padrao
                break
        self.fechar(win)
        return r

    def editar(self, win, y, x, w, valor="", modo="texto", saidas=(), maxlen=60, substituir=True):
        win = win or self.scr
        buf = list(str(valor))
        pos = len(buf)
        novo = bool(buf) and substituir   # 1a tecla digitada substitui o conteudo sugerido
        self._cursor(1)
        while True:
            txt = "".join(buf)
            mostra = "*" * len(txt) if modo == "senha" else txt
            ini = max(0, pos - w + 1)
            self.put(y, x, mostra[ini:ini + w].ljust(w), self.A["IN"], win)
            try:
                win.move(y, x + pos - ini)
            except curses.error:
                pass
            k = self.tecla(win)
            if k in ("CLICK", "DCLICK") and k not in saidas:
                rel = self.no_win(win)
                if rel and rel[0] == y and x <= rel[1] < x + w:
                    pos = min(len(buf), ini + rel[1] - x)   # clique dentro do campo posiciona o cursor
                    novo = False
                continue
            primeira, novo = novo, False
            if k == "ENTER" or k in saidas:
                self._cursor(0)
                return txt, k
            if k == "ESC":
                self._cursor(0)
                return None, "ESC"
            if k == "BACKSPACE":
                if pos > 0:
                    del buf[pos - 1]
                    pos -= 1
            elif k == "DEL":
                if pos < len(buf):
                    del buf[pos]
            elif k == "LEFT":
                pos = max(0, pos - 1)
            elif k == "RIGHT":
                pos = min(len(buf), pos + 1)
            elif k == "HOME":
                pos = 0
            elif k == "END":
                pos = len(buf)
            elif len(k) == 1 and len(buf) < maxlen:
                if modo in ("moeda", "qtd") and k not in "0123456789,.-%":
                    continue
                if modo == "int" and not k.isdigit():
                    continue
                if modo == "data" and k not in "0123456789/":
                    continue
                if modo == "sn":
                    k = k.upper()
                    if k not in "SN":
                        continue
                    buf, pos = [k], 1
                    continue
                if primeira:
                    buf, pos = [], 0
                buf.insert(pos, k)
                pos += 1

    def perguntar(self, rotulo, valor="", modo="texto", largura=20, titulo=""):
        w = max(len(rotulo) + largura + 7, len(titulo) + 8, 34)
        win = self.janela(5, w, titulo)
        self.put(2, 2, rotulo, 0, win)
        r, _ = self.editar(win, 2, 3 + len(rotulo), largura, valor, modo)
        self.fechar(win)
        return r

    def menu(self, titulo, itens, sel=0, y=None):
        w = max(max(len(t) for _, t in itens) + 12, len(titulo) + 8)
        h = len(itens) + 4
        win = self.janela(h, w, titulo, "DLG", y=y)
        sel = max(0, min(sel, len(itens) - 1))
        while True:
            for i, (k, t) in enumerate(itens):
                self.put(2 + i, 2, f"  {k}  {t}".ljust(w - 4), self.A["SEL"] if i == sel else 0, win)
            k = self.tecla(win)
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel and 2 <= rel[0] < 2 + len(itens) and 1 <= rel[1] < w - 1:
                    sel, k = rel[0] - 2, "ENTER"     # clique escolhe a opcao
                elif rel is None and self.rodape_tela() == "ESC":
                    k = "ESC"
            if k in ("UP", "WHEELUP"):
                sel = (sel - 1) % len(itens)
            elif k in ("DOWN", "WHEELDOWN"):
                sel = (sel + 1) % len(itens)
            elif k == "ENTER":
                r = itens[sel][0]
                break
            elif k == "ESC":
                r = None
                break
            else:
                m = [i for i, (kk, _) in enumerate(itens) if kk.upper() == k.upper()]
                if m:
                    r = itens[m[0]][0]
                    break
        self.fechar(win)
        return r

    def lista(self, titulo, colunas, linhas, rodape="ENTER Seleciona   ESC Volta", saidas=(), sel=0, busca=True):
        """Lista com rolagem e busca digitando. colunas: [(titulo, largura(0=resto), 'e'|'d')]
        Retorna (indice_original | None, tecla)."""
        H, W = self.scr.getmaxyx()
        win = self.janela(H - 2, W - 2, titulo, "N")
        h, w = win.getmaxyx()
        util = w - 4
        fixas = sum(c[1] for c in colunas if c[1] > 0) + len(colunas) - 1
        cols = [(t, (lg if lg > 0 else max(8, util - fixas)), a) for t, lg, a in colunas]
        textos = [sem_acento(" ".join(str(v) for v in ln)) for ln in linhas]
        termo = ""

        def filtrar():
            ts = sem_acento(termo).split()
            return [i for i, t in enumerate(textos) if all(p in t for p in ts)]

        vis = filtrar()
        pos = vis.index(sel) if sel in vis else 0
        top = 0
        area = h - 5
        while True:
            win.erase()
            self.moldura(win, 0, 0, h, w, titulo, self.A["N"])
            self.put(1, 2, fmt_linha([c[0] for c in cols], cols)[:util], self.A["HL"], win)
            if pos < top:
                top = pos
            if pos >= top + area:
                top = pos - area + 1
            for r in range(area):
                j = top + r
                if j >= len(vis):
                    break
                txt = fmt_linha(linhas[vis[j]], cols).ljust(util)[:util]
                self.put(2 + r, 2, txt, self.A["SEL"] if j == pos else 0, win)
            if not linhas:
                self.put(3, 4, "(nenhum registro)", self.A["DIM"], win)
            cnt = f"{len(vis)} registro(s)"
            if busca:
                self.put(h - 3, 2, f"Buscar: {termo}_"[:util - len(cnt) - 2], self.A["HL"], win)
            self.put(h - 3, w - 2 - len(cnt), cnt, self.A["DIM"], win)
            self.put(h - 2, 2, rodape[:util].ljust(util), self.A["BAR"], win)
            k = self.tecla(win)
            n = len(vis)
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel is None:
                    k = self.rodape_tela() or ""
                elif rel[0] == h - 2:
                    k = tecla_em(rodape, rel[1] - 2) or ""   # clique num atalho do rodape
                elif 2 <= rel[0] < 2 + area and top + rel[0] - 2 < n:
                    novo_pos = top + rel[0] - 2
                    k = "ENTER" if (k == "DCLICK" and novo_pos == pos) else ""
                    pos = novo_pos
                else:
                    k = ""
            elif k == "WHEELUP":
                pos, k = max(0, pos - 3), ""
            elif k == "WHEELDOWN":
                pos, k = min(max(0, n - 1), pos + 3), ""
            if not k:
                continue
            if k == "UP":
                pos = max(0, pos - 1)
            elif k == "DOWN":
                pos = min(max(0, n - 1), pos + 1)
            elif k == "PGUP":
                pos = max(0, pos - area)
            elif k == "PGDN":
                pos = min(max(0, n - 1), pos + area)
            elif k == "HOME":
                pos = 0
            elif k == "END":
                pos = max(0, n - 1)
            elif k == "ENTER":
                if vis:
                    self.fechar(win)
                    return vis[pos], "ENTER"
            elif k == "ESC":
                if termo:
                    termo, vis, pos = "", None, 0
                    vis = filtrar()
                else:
                    self.fechar(win)
                    return None, "ESC"
            elif k in saidas:
                self.fechar(win)
                return (vis[pos] if vis else None), k
            elif k == "BACKSPACE" and busca:
                termo = termo[:-1]
                vis, pos = filtrar(), 0
            elif busca and len(k) == 1:
                termo += k
                vis, pos = filtrar(), 0

    def ver_texto(self, titulo, texto, rodape="Setas/PgUp/PgDn rolam   ESC Volta", saidas=()):
        linhas = texto.split("\n")
        H, W = self.scr.getmaxyx()
        w = min(W - 2, max(max(len(x) for x in linhas) + 6, len(rodape) + 6, 50))
        win = self.janela(H - 2, w, titulo, "DLG")
        h, _ = win.getmaxyx()
        area = h - 4
        top = 0
        while True:
            win.erase()
            self.moldura(win, 0, 0, h, w, titulo, self.A["DLG"])
            for r in range(area):
                if top + r < len(linhas):
                    self.put(1 + r, 3, linhas[top + r], 0, win)
            self.put(h - 2, 2, rodape[:w - 4].ljust(w - 4), self.A["SEL"], win)
            k = self.tecla(win)
            mx = max(0, len(linhas) - area)
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel is None:
                    k = self.rodape_tela() or ""
                elif rel[0] == h - 2:
                    k = tecla_em(rodape, rel[1] - 2) or ""
                else:
                    k = ""
            elif k == "WHEELUP":
                top, k = max(0, top - 3), ""
            elif k == "WHEELDOWN":
                top, k = min(mx, top + 3), ""
            if k == "UP":
                top = max(0, top - 1)
            elif k == "DOWN":
                top = min(mx, top + 1)
            elif k == "PGUP":
                top = max(0, top - area)
            elif k == "PGDN":
                top = min(mx, top + area)
            elif k == "HOME":
                top = 0
            elif k == "END":
                top = mx
            elif k in ("ESC", "ENTER"):
                self.fechar(win)
                return "ESC"
            elif k in saidas:
                self.fechar(win)
                return k

    def formulario(self, titulo, campos):
        """campos: [{nome, rotulo, valor, modo, larg, max, leitura}] -> dict de strings ou None"""
        lr = max(len(c["rotulo"]) for c in campos)
        lw = max(c.get("larg", 30) for c in campos)
        rod = "ENTER/Setas: campos   F10: Gravar   ESC: Cancela"
        w = max(lr + lw + 8, len(rod) + 6, len(titulo) + 8)
        h = len(campos) + 6
        win = self.janela(h, w, titulo)
        vals = {c["nome"]: str(c.get("valor", "") if c.get("valor") is not None else "") for c in campos}
        self.put(h - 2, 2, rod, self.A["DLGB"], win)

        def desenha():
            for j, c in enumerate(campos):
                self.put(2 + j, 2, c["rotulo"].rjust(lr), 0, win)
                lg = c.get("larg", 30)
                mostra = "*" * len(vals[c["nome"]]) if c.get("modo") == "senha" else vals[c["nome"]]
                self.put(2 + j, lr + 4, mostra[:lg].ljust(lg), self.A["DLG"] if c.get("leitura") else self.A["IN"],
                         win)

        editaveis = [j for j, c in enumerate(campos) if not c.get("leitura")]
        if not editaveis:
            return vals
        desenha()
        i = 0
        while True:
            c = campos[editaveis[i]]
            r, k = self.editar(win, 2 + editaveis[i], lr + 4, c.get("larg", 30), vals[c["nome"]],
                               c.get("modo", "texto"), saidas=("UP", "DOWN", "TAB", "F10", "CLICK", "DCLICK"),
                               maxlen=c.get("max", max(60, c.get("larg", 30))))
            if r is None:
                self.fechar(win)
                return None
            vals[c["nome"]] = r
            desenha()
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel and 2 <= rel[0] < 2 + len(campos) and (rel[0] - 2) in editaveis:
                    i = editaveis.index(rel[0] - 2)     # clique num campo vai direto para ele
                    continue
                t = tecla_em(rod, rel[1] - 2) if rel and rel[0] == h - 2 else None
                if t == "ESC":
                    self.fechar(win)
                    return None
                if t != "F10":
                    continue
                k = "F10"
            if k == "F10":
                break
            if k == "UP":
                i = max(0, i - 1)
            elif i == len(editaveis) - 1:
                if k == "ENTER":
                    break
            else:
                i += 1
        self.fechar(win)
        return vals

    def form_ok(self, titulo, campos, validar):
        while True:
            v = self.formulario(titulo, campos)
            if v is None:
                return None
            try:
                return validar(v)
            except (ValueError, sqlite3.IntegrityError) as e:
                txt = str(e)
                if "UNIQUE" in txt:
                    txt = "Já existe um registro com este código/login."
                self.msg(txt, "erro")
                for c in campos:
                    c["valor"] = v[c["nome"]]

    def autorizar(self, motivo):
        if self.user["nivel"] in ("admin", "gerente"):
            return self.user["id"]
        v = self.formulario(f"SENHA DO GERENTE - {motivo}"[:60], [
            {"nome": "login", "rotulo": "Login do gerente", "larg": 20},
            {"nome": "senha", "rotulo": "Senha", "modo": "senha", "larg": 20}])
        if not v:
            return None
        u = self.db.login(v["login"], v["senha"])
        if u and u["nivel"] in ("admin", "gerente"):
            self.db.log(u["id"], "AUTORIZACAO", f"{motivo} (operador {self.user['login']})")
            return u["id"]
        self.msg("Autorização negada.", "erro")
        return None

    def seguro(self, func, *a):
        try:
            return func(*a)
        except Exception as e:  # noqa: BLE001
            with open(os.path.join(BASE, "erros.log"), "a", encoding="utf-8") as f:
                f.write(f"\n[{agora()}]\n{traceback.format_exc()}")
            try:
                self.db.c.rollback()
            except Exception:  # noqa: BLE001
                pass
            self.msg(f"Ocorreu um erro inesperado:\n{e}\n\nDetalhes gravados em erros.log", "erro")

    def exportar_csv(self, nome, cabecalho, linhas):
        os.makedirs(DIR_RELAT, exist_ok=True)
        caminho = os.path.join(DIR_RELAT, f"{nome}_{dt.datetime.now():%Y%m%d_%H%M%S}.csv")
        with open(caminho, "w", newline="", encoding="utf-8-sig") as f:
            wr = csv.writer(f, delimiter=";")
            wr.writerow(cabecalho)
            for ln in linhas:
                wr.writerow(ln)
        self.msg(f"Arquivo gerado:\n{caminho}\n\n(abre direto no Excel)")

    # ------------------------------------------------------------ login / menu
    def logo(self, y0=2):
        H, W = self.scr.getmaxyx()
        for i, ln in enumerate(LOGO):
            self.put(y0 + i, (W - 21) // 2, ln, self.A["HL"])
        sub = "M E R C A D I N H O   -   v" + VERSAO
        self.put(y0 + len(LOGO), (W - len(sub)) // 2, sub, self.A["NB"])

    def tela_login(self):
        while True:
            self.user = None
            self.fundo("ACESSO AO SISTEMA", "ESC Sair do sistema")
            self.logo()
            v = self.formulario("LOGIN", [
                {"nome": "login", "rotulo": "Usuário", "larg": 20},
                {"nome": "senha", "rotulo": "Senha", "modo": "senha", "larg": 20}])
            if v is None:
                if self.sim("Deseja sair do sistema?"):
                    return False
                continue
            u = self.db.login(v["login"], v["senha"])
            if u:
                self.user = u
                self.db.log(u["id"], "LOGIN")
                if v["login"].strip().lower() == "admin" and v["senha"] == "admin":
                    self.msg("Você está usando a senha padrão (admin).\nTroque-a no menu S - Trocar minha senha.",
                             "erro")
                return True
            self.msg("Usuário ou senha inválidos.", "erro")

    def menu_principal(self):
        itens = [("1", "Frente de Caixa (PDV)"), ("2", "Caixa: abertura, sangria, fechamento"),
                 ("3", "Produtos"), ("4", "Estoque"), ("5", "Clientes e Fiado"),
                 ("6", "Fornecedores e Contas a Pagar"), ("7", "Relatórios"), ("8", "Usuários"),
                 ("9", "Configurações e Backup"), ("S", "Trocar minha senha"), ("0", "Sair / Trocar usuário")]
        acesso = {"operador": set("125S0"), "gerente": set("12345679S0"), "admin": set("123456789S0")}
        acoes = {"1": self.pdv, "2": self.menu_caixa, "3": self.produtos, "4": self.menu_estoque,
                 "5": self.clientes, "6": self.menu_fornecedores, "7": self.menu_relatorios,
                 "8": self.usuarios, "9": self.menu_config, "S": self.trocar_senha}
        sel = 0
        while True:
            self.fundo("MENU PRINCIPAL", "Setas, número ou mouse escolhe   ENTER confirma   ESC sai")
            self.logo(1)
            cx = self.db.caixa_aberto(self.user["id"])
            st = f"Caixa nº {cx['id']} ABERTO" if cx else "Caixa FECHADO"
            H, W = self.scr.getmaxyx()
            self.put(H - 2, 2, st, self.A["HL"] if cx else self.A["DIM"])
            k = self.menu("MENU PRINCIPAL", itens, sel, y=8 if H < 30 else 9)
            if k is None or k == "0":
                if self.sim("Sair / trocar de usuário?", True):
                    self.db.log(self.user["id"], "LOGOUT")
                    return
                continue
            sel = [i for i, (kk, _) in enumerate(itens) if kk == k][0]
            if k not in acesso.get(self.user["nivel"], set()):
                self.msg("Seu usuário não tem acesso a esta opção.", "erro")
                continue
            self.seguro(acoes[k])

    def trocar_senha(self):
        def ok(v):
            if not confere_senha(v["atual"], self.db.q1("SELECT senha FROM usuarios WHERE id=?",
                                                         (self.user["id"],))["senha"]):
                raise ValueError("Senha atual incorreta.")
            if len(v["nova"]) < 4:
                raise ValueError("A nova senha deve ter pelo menos 4 caracteres.")
            if v["nova"] != v["conf"]:
                raise ValueError("A confirmação não confere.")
            self.db.x("UPDATE usuarios SET senha=? WHERE id=?", (hash_senha(v["nova"]), self.user["id"]))
            self.db.commit()
            return True
        if self.form_ok("TROCAR MINHA SENHA", [
                {"nome": "atual", "rotulo": "Senha atual", "modo": "senha", "larg": 20},
                {"nome": "nova", "rotulo": "Nova senha", "modo": "senha", "larg": 20},
                {"nome": "conf", "rotulo": "Confirme a nova", "modo": "senha", "larg": 20}], ok):
            self.db.log(self.user["id"], "TROCAR SENHA")
            self.msg("Senha alterada com sucesso.")

    # =========================================================== FRENTE DE CAIXA
    def venda_nova(self):
        self.v = {"itens": [], "desconto": 0, "cliente": None, "qtd": None}

    def totais(self):
        ativos = [i for i in self.v["itens"] if not i["cancelado"]]
        sub = sum(i["total"] for i in ativos)
        return ativos, sub, sub - self.v["desconto"]

    def desenha_pdv(self, cx):
        H, W = self.scr.getmaxyx()
        self.fundo(f"FRENTE DE CAIXA - Caixa nº {cx['id']}",
                   "F7 Desc.venda  F8 Cliente  F10 Finalizar/Pagar  F1 Ajuda  ESC Cancela/Sai")
        v = self.v
        ativos, sub, total = self.totais()
        status = "VENDA EM ANDAMENTO" if v["itens"] else "CAIXA LIVRE"
        self.put(1, 1, f" {status} ", self.A["TOTAL"] if v["itens"] else self.A["SEL"])
        extra = []
        if v["cliente"]:
            extra.append("Cliente: " + v["cliente"]["nome"][:28])
        if v["qtd"]:
            extra.append("Próx. qtd: " + fmt_qtd(v["qtd"]))
        self.put(1, len(status) + 5, "   ".join(extra), self.A["HL"])
        # quadro de itens
        hb = H - 11
        self.moldura(self.scr, 2, 0, hb, W, "ITENS DA VENDA")
        cols = [("Item", 4, "d"), ("Código", 13, "e"), ("Descrição", 0, "e"), ("Qtd", 8, "d"),
                ("Un", 3, "e"), ("Unitário", 10, "d"), ("Total", 11, "d")]
        util = W - 4
        fix = sum(c[1] for c in cols if c[1]) + len(cols) - 1
        cols = [(t, lg if lg else max(8, util - fix), a) for t, lg, a in cols]
        self.put(3, 2, fmt_linha([c[0] for c in cols], cols), self.A["HL"])
        area = hb - 3
        itens = v["itens"]
        ini = max(0, len(itens) - area)
        for r, it in enumerate(itens[ini:]):
            n = ini + r + 1
            desc = ("[CANCELADO] " if it["cancelado"] else "") + it["desc"]
            vals = (f"{n:03d}", it["codigo"], desc, fmt_qtd(it["qtd"], it["un"]), it["un"],
                    fmt_moeda(it["preco"], False), fmt_moeda(it["total"], False))
            self.put(4 + r, 2, fmt_linha(vals, cols), self.A["DIM"] if it["cancelado"] else 0)
        # ultimo item / totais
        yb = H - 9
        wr = 36
        wl = W - wr
        self.moldura(self.scr, yb, 0, 5, wl, "ÚLTIMO ITEM")
        ult = next((i for i in reversed(itens) if not i["cancelado"]), None)
        if ult:
            self.put(yb + 1, 2, ult["desc"][:wl - 4], self.A["HL"])
            self.put(yb + 2, 2, (f"{fmt_qtd(ult['qtd'], ult['un'])} {ult['un']} x {fmt_moeda(ult['preco'])}"
                                 f" = {fmt_moeda(ult['total'])}")[:wl - 4], self.A["NB"])
            if ult["desconto"]:
                self.put(yb + 3, 2, f"Desconto no item: {fmt_moeda(ult['desconto'])}"[:wl - 4])
        self.moldura(self.scr, yb, wl, 5, wr, "TOTAIS")
        lt = wr - 4
        self.put(yb + 1, wl + 2, linha_valor(f"Subtotal ({len(ativos)} itens)", fmt_moeda(sub), lt))
        self.put(yb + 2, wl + 2, linha_valor("Desconto", fmt_moeda(v["desconto"]), lt))
        self.put(yb + 3, wl + 2, linha_valor(" TOTAL", fmt_moeda(total) + " ", lt), self.A["TOTAL"])
        self.put(H - 4, 2, "Dica: 3*código = 3 unidades | produto KG pede o peso | lê etiqueta de balança"
                 [:W - 4], self.A["DIM"])
        self.put(H - 3, 2, "CÓDIGO / EAN:", self.A["HL"])
        self.put(H - 2, 0, " F2 Consulta preço  F3 Buscar  F4 Quantidade  F5 Desc.item  F6 Cancela item"
                 .ljust(W)[:W], self.A["DIM"])

    def pdv(self):
        cx = self.db.caixa_aberto(self.user["id"])
        if not cx:
            if not self.sim("Seu caixa está FECHADO.\nDeseja abrir o caixa agora?", True):
                return
            if not self.abrir_caixa():
                return
            cx = self.db.caixa_aberto(self.user["id"])
        self.venda_nova()
        pendente = ""
        atalhos = " F2 Consulta preço  F3 Buscar  F4 Quantidade  F5 Desc.item  F6 Cancela item"
        while True:
            self.desenha_pdv(cx)
            H, W = self.scr.getmaxyx()
            r, k = self.editar(self.scr, H - 3, 16, min(30, W - 18), pendente, "texto",
                               saidas=("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F10", "F12", "CLICK",
                                       "DCLICK"), maxlen=40, substituir=False)
            pendente = ""
            if k in ("CLICK", "DCLICK"):
                my, mx = self.mouse
                k = tecla_em(atalhos, mx) if my == H - 2 else self.rodape_tela()
                if not k:
                    pendente = r or ""     # clique fora dos atalhos: mantem o que foi digitado
                    continue
                if k == "ENTER":
                    k = "F10"
            if k == "ESC":
                if self.v["itens"] and any(not i["cancelado"] for i in self.v["itens"]):
                    if self.sim("Cancelar a venda em andamento?"):
                        if self.db.cfg("cancelar_exige_gerente") == "S" and not self.autorizar("Cancelar venda"):
                            continue
                        ativos, sub, total = self.totais()
                        self.db.log(self.user["id"], "VENDA ABANDONADA", f"{len(ativos)} itens {fmt_moeda(total)}")
                        self.venda_nova()
                    continue
                return
            if k == "ENTER":
                if r and r.strip():
                    self.seguro(self.pdv_lancar, r.strip())
            elif k == "F1":
                self.msg("TECLAS DA FRENTE DE CAIXA\n\n"
                         "ENTER  lança o código digitado (ou EAN)\n"
                         "3*cód  lança 3 unidades do produto\n"
                         "F2     consulta preço sem lançar\n"
                         "F3     busca produto pelo nome\n"
                         "F4     define a quantidade do próximo item\n"
                         "F5     desconto em um item\n"
                         "F6     cancela um item\n"
                         "F7     desconto na venda toda\n"
                         "F8     informa o cliente (obrigatório p/ fiado)\n"
                         "F10    finaliza e recebe o pagamento\n"
                         "ESC    cancela a venda / volta ao menu\n\n"
                         "MOUSE: clique nos atalhos da barra de baixo,\n"
                         "nas opções dos menus e nas linhas das listas\n"
                         "(duplo clique abre). A rodinha rola as listas.")
            elif k == "F2":
                c = self.perguntar("Código/EAN:", "", "texto", 20, "CONSULTA DE PREÇO")
                if c:
                    p, qb, tot = self.db.ler_codigo(c.strip())
                    if p:
                        self.msg(f"{p['descricao']}\n\nPreço: {fmt_moeda(p['preco'])} / {p['unidade']}\n"
                                 f"Estoque: {fmt_qtd(p['estoque'], p['unidade'])} {p['unidade']}")
                    else:
                        self.msg("Produto não encontrado.", "erro")
            elif k == "F3":
                p = self.escolher_produto("BUSCAR PRODUTO (digite parte do nome)")
                if p:
                    self.seguro(self._add_item, p, self.v["qtd"])
            elif k == "F4":
                s = self.perguntar("Quantidade do próximo item:", "", "qtd", 10, "QUANTIDADE")
                if s:
                    try:
                        q = ler_qtd(s)
                        if q <= 0:
                            raise ValueError("Quantidade deve ser maior que zero.")
                        self.v["qtd"] = q
                    except ValueError as e:
                        self.msg(str(e), "erro")
            elif k == "F5":
                self.pdv_desconto_item()
            elif k == "F6":
                self.pdv_cancelar_item()
            elif k == "F7":
                self.pdv_desconto_venda()
            elif k == "F8":
                c = self.escolher_cliente()
                if c:
                    self.v["cliente"] = c
            elif k in ("F10", "F12"):
                ativos, sub, total = self.totais()
                if not ativos:
                    self.msg("Nenhum item lançado.", "erro")
                    continue
                if self.seguro(self.pagamento, cx):
                    self.venda_nova()

    def pdv_lancar(self, cod):
        qtd = self.v["qtd"]
        if "*" in cod:
            a, b = cod.split("*", 1)
            try:
                qtd = ler_qtd(a)
            except ValueError as e:
                self.msg(str(e), "erro")
                return
            cod = b.strip()
        p, qb, tot = self.db.ler_codigo(cod)
        if not p:
            self.msg(f"Produto não encontrado: {cod}", "erro")
            return
        self._add_item(p, qtd, qb, tot)

    def _add_item(self, p, qtd=None, qb=None, tot=None):
        if qb is not None:
            qtd = qb
        if qtd is None:
            if p["unidade"] == "KG":
                s = self.perguntar("Peso (kg):", "", "qtd", 10, p["descricao"][:40])
                if s is None:
                    return
                try:
                    qtd = ler_qtd(s)
                except ValueError as e:
                    self.msg(str(e), "erro")
                    return
            else:
                qtd = 1.0
        if qtd <= 0:
            self.msg("Quantidade deve ser maior que zero.", "erro")
            return
        preco = p["preco"]
        if preco <= 0 and tot is None:
            s = self.perguntar("Preço unitário:", "", "moeda", 12, "PRODUTO SEM PREÇO")
            if not s:
                return
            try:
                preco = ler_moeda(s)
            except ValueError as e:
                self.msg(str(e), "erro")
                return
            if preco <= 0:
                return
        if self.db.cfg("bloquear_estoque_negativo") == "S":
            no_carrinho = sum(i["qtd"] for i in self.v["itens"] if i["pid"] == p["id"] and not i["cancelado"])
            if p["estoque"] - no_carrinho - qtd < -1e-9:
                self.msg(f"Estoque insuficiente para {p['descricao']}.\n"
                         f"Disponível: {fmt_qtd(p['estoque'] - no_carrinho, p['unidade'])}", "erro")
                return
        bruto = tot if tot is not None else valor_item(qtd, preco)
        self.v["itens"].append({"pid": p["id"], "codigo": p["codigo"], "desc": p["descricao"], "un": p["unidade"],
                                "qtd": qtd, "preco": preco, "bruto": bruto, "desconto": 0, "total": bruto,
                                "custo": p["custo"], "cancelado": False})
        self.v["qtd"] = None

    def _num_item(self, titulo):
        ativos = [n for n, i in enumerate(self.v["itens"], 1) if not i["cancelado"]]
        if not ativos:
            self.msg("Nenhum item lançado.", "erro")
            return None
        s = self.perguntar("Nº do item:", str(ativos[-1]), "int", 5, titulo)
        if not s:
            return None
        n = int(s)
        if n not in ativos:
            self.msg("Item inválido ou já cancelado.", "erro")
            return None
        return self.v["itens"][n - 1]

    def _ler_desconto(self, base, titulo):
        s = self.perguntar("Desconto (R$ ou %):", "", "moeda", 10, titulo)
        if not s:
            return None
        try:
            if "%" in s:
                pct = _dec(s.replace("%", ""), "Percentual")
                d = int((Decimal(base) * pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            else:
                d = ler_moeda(s)
        except ValueError as e:
            self.msg(str(e), "erro")
            return None
        if d < 0 or d >= base:
            self.msg("Desconto inválido.", "erro")
            return None
        try:
            mx = Decimal(self.db.cfg("desconto_max") or "0")
        except InvalidOperation:
            mx = Decimal(0)
        if Decimal(d) * 100 > Decimal(base) * mx:
            if not self.autorizar(f"Desconto de {fmt_moeda(d)}"):
                return None
        return d

    def pdv_desconto_item(self):
        it = self._num_item("DESCONTO NO ITEM")
        if not it:
            return
        d = self._ler_desconto(it["bruto"], "DESCONTO NO ITEM")
        if d is not None:
            it["desconto"] = d
            it["total"] = it["bruto"] - d

    def pdv_desconto_venda(self):
        ativos, sub, total = self.totais()
        if not ativos:
            self.msg("Nenhum item lançado.", "erro")
            return
        d = self._ler_desconto(sub, "DESCONTO NA VENDA")
        if d is not None:
            self.v["desconto"] = d

    def pdv_cancelar_item(self):
        it = self._num_item("CANCELAR ITEM")
        if not it:
            return
        if not self.sim(f"Cancelar o item:\n{it['desc']}  ({fmt_moeda(it['total'])})?"):
            return
        if self.db.cfg("cancelar_exige_gerente") == "S" and not self.autorizar("Cancelar item"):
            return
        it["cancelado"] = True
        ativos, sub, total = self.totais()
        if self.v["desconto"] >= sub:
            self.v["desconto"] = 0
        self.db.log(self.user["id"], "CANCELAR ITEM", f"{it['desc']} {fmt_moeda(it['total'])}")

    def pagamento(self, cx):
        v = self.v
        ativos, sub, total = self.totais()
        pags = []
        titulo = "FINALIZAR VENDA - PAGAMENTO"
        win = self.janela(20, 66, titulo, "DLG")
        h, w = win.getmaxyx()
        while True:
            efetivo = sum(p[1] - p[2] for p in pags)
            troco = sum(p[2] for p in pags)
            falta = total - efetivo
            win.erase()
            self.moldura(win, 0, 0, h, w, titulo, self.A["DLG"])
            self.put(2, 3, linha_valor("Total da venda:", fmt_moeda(total), 32), self.A["DLGB"], win)
            self.put(3, 3, linha_valor("Recebido:", fmt_moeda(efetivo + troco), 32), 0, win)
            if falta > 0:
                self.put(4, 3, linha_valor(" FALTA PAGAR:", fmt_moeda(falta) + " ", 32), self.A["ERR"], win)
            else:
                self.put(4, 3, linha_valor(" TROCO:", fmt_moeda(troco) + " ", 32), self.A["TOTAL"], win)
            self.put(6, 3, "FORMAS DE PAGAMENTO", self.A["DLGB"], win)
            for n, (_, nome) in enumerate(FORMAS, 1):
                self.put(6 + n, 5, f"{n} - {nome}", 0, win)
            self.put(6, 36, "LANÇADOS", self.A["DLGB"], win)
            for j, (f, val, tr) in enumerate(pags[-6:]):
                self.put(7 + j, 36, f"{NOME_FORMA[f][:14]:<14} {fmt_moeda(val, False):>11}", 0, win)
            if v["cliente"]:
                self.put(14, 3, f"Cliente: {v['cliente']['nome'][:45]}", 0, win)
            if falta > 0:
                rod = "Clique ou tecle o nº da forma   DEL remove último   ESC volta"
            else:
                rod = "ENTER finaliza a venda   DEL remove último   ESC volta"
            self.put(h - 2, 2, rod.ljust(w - 4), self.A["SEL"], win)
            k = self.tecla(win)
            if k in ("CLICK", "DCLICK"):
                rel = self.no_win(win)
                if rel and 7 <= rel[0] < 7 + len(FORMAS) and 3 <= rel[1] < 32:
                    k = str(rel[0] - 6)                 # clique na forma de pagamento
                elif rel and rel[0] == h - 2:
                    k = tecla_em(rod, rel[1] - 2) or ""
                else:
                    k = ""
            if k == "ESC":
                self.fechar(win)
                return False
            if k in ("DEL", "BACKSPACE"):
                if pags:
                    pags.pop()
                continue
            if k == "ENTER" and falta <= 0:
                break
            if falta > 0 and k in ("1", "2", "3", "4", "5", "6"):
                forma = FORMAS[int(k) - 1][0]
                rot = f"Valor ({NOME_FORMA[forma]}):"
                self.put(16, 3, rot, self.A["DLGB"], win)
                s, _ = self.editar(win, 16, 4 + len(rot), 14, fmt_moeda(falta, False), "moeda")
                if not s:
                    continue
                try:
                    val = ler_moeda(s)
                except ValueError as e:
                    self.msg(str(e), "erro")
                    continue
                if val <= 0:
                    continue
                tr = 0
                if forma == "DIN":
                    tr = max(0, val - falta)
                elif val > falta:
                    self.msg("Só o pagamento em dinheiro pode ser maior que o restante (troco).", "erro")
                    continue
                if forma == "FIA":
                    if not v["cliente"]:
                        c = self.escolher_cliente()
                        if not c:
                            continue
                        v["cliente"] = c
                    c = self.db.q1("SELECT * FROM clientes WHERE id=?", (v["cliente"]["id"],))
                    saldo = self.db.saldo_cliente(c["id"])
                    if saldo + val > c["limite"]:
                        if not self.sim(f"Limite de fiado excedido!\nLimite: {fmt_moeda(c['limite'])}   "
                                        f"Devendo: {fmt_moeda(saldo)}\nLiberar mesmo assim (senha do gerente)?"):
                            continue
                        if not self.autorizar("Fiado acima do limite"):
                            continue
                pags.append((forma, val, tr))
        self.fechar(win)
        cid = v["cliente"]["id"] if v["cliente"] else None
        vid = self.db.finalizar_venda(cx["id"], self.user["id"], cid, v["itens"], v["desconto"], pags)
        _, erro = self.imprimir_cupom(vid)
        txt = f"VENDA Nº {vid:06d} FINALIZADA!\n\nTotal: {fmt_moeda(total)}"
        if troco:
            txt += f"\n\n>>>  TROCO: {fmt_moeda(troco)}  <<<"
        if erro:
            txt += f"\n\nFalha ao imprimir: {erro}\n(o cupom foi salvo na pasta cupons)"
        self.msg(txt)
        return True

    def imprimir_cupom(self, vid):
        return salvar_imprimir(self.db, self.db.texto_cupom(vid), f"{dt.date.today():%Y-%m}", f"venda_{vid:06d}.txt")

    # =========================================================== CAIXA
    def abrir_caixa(self):
        if self.db.caixa_aberto(self.user["id"]):
            self.msg("Seu caixa já está aberto.", "erro")
            return False
        s = self.perguntar("Fundo de troco (R$):", "0,00", "moeda", 12, "ABERTURA DE CAIXA")
        if s is None:
            return False
        try:
            fundo = ler_moeda(s)
            if fundo < 0:
                raise ValueError("Valor inválido.")
        except ValueError as e:
            self.msg(str(e), "erro")
            return False
        cid = self.db.abrir_caixa(self.user["id"], fundo)
        self.msg(f"Caixa nº {cid} aberto com fundo de {fmt_moeda(fundo)}.")
        return True

    def menu_caixa(self):
        sel = 0
        itens = [("1", "Abrir caixa"), ("2", "Sangria (retirada de dinheiro)"), ("3", "Suprimento (reforço de troco)"),
                 ("4", "Leitura parcial (relatório X)"), ("5", "Fechar caixa"), ("6", "Consultar / cancelar vendas"),
                 ("7", "Histórico de caixas"), ("0", "Voltar")]
        while True:
            cx = self.db.caixa_aberto(self.user["id"])
            self.fundo("CAIXA", "ESC Volta")
            self.put(2, 2, (f"Caixa nº {cx['id']} ABERTO desde {fmt_dh(cx['aberto_em'])}" if cx
                            else "Seu caixa está FECHADO"), self.A["HL"])
            k = self.menu("CAIXA", itens, sel)
            if k in (None, "0"):
                return
            sel = int(k) - 1
            if k == "1":
                self.abrir_caixa()
            elif k in ("2", "3", "4", "5") and not cx:
                self.msg("Seu caixa está fechado. Abra o caixa primeiro.", "erro")
            elif k in ("2", "3"):
                tipo = "SANGRIA" if k == "2" else "SUPRIMENTO"
                v = self.formulario(tipo, [{"nome": "valor", "rotulo": "Valor (R$)", "modo": "moeda", "larg": 12},
                                           {"nome": "motivo", "rotulo": "Motivo", "larg": 30}])
                if not v:
                    continue
                try:
                    val = ler_moeda(v["valor"])
                    if val <= 0:
                        raise ValueError("Valor deve ser maior que zero.")
                except ValueError as e:
                    self.msg(str(e), "erro")
                    continue
                if tipo == "SANGRIA":
                    esp = self.db.resumo_caixa(cx["id"])["esperado"]
                    if val > esp and not self.sim(f"Valor maior que o dinheiro esperado na gaveta "
                                                  f"({fmt_moeda(esp)}).\nConfirma?"):
                        continue
                self.db.mov_caixa(cx["id"], tipo, val, v["motivo"], self.user["id"])
                txt = (f"{self.db.cfg('loja_nome').center(40)}\n{'-' * 40}\n{('COMPROVANTE DE ' + tipo).center(40)}\n"
                       f"Caixa nº {cx['id']}   {fmt_dh(agora())}\n{linha_valor('VALOR', fmt_moeda(val))}\n"
                       f"Motivo: {v['motivo']}\nOperador: {self.user['nome']}\n\n{'_' * 40}\n"
                       f"{'Assinatura'.center(40)}")
                salvar_imprimir(self.db, txt, "caixa", f"{tipo.lower()}_{cx['id']}_{dt.datetime.now():%H%M%S}.txt")
                self.msg(f"{tipo} de {fmt_moeda(val)} registrada.")
            elif k == "4":
                txt = self.db.texto_resumo_caixa(cx["id"])
                if self.ver_texto("LEITURA PARCIAL (X)", txt, "F2 Imprimir   Setas rolam   ESC Volta",
                                  ("F2",)) == "F2":
                    salvar_imprimir(self.db, txt, "caixa", f"leituraX_{cx['id']}_{dt.datetime.now():%H%M%S}.txt")
            elif k == "5":
                self.fechar_caixa(cx)
            elif k == "6":
                self.consultar_vendas()
            elif k == "7":
                self.historico_caixas()

    def fechar_caixa(self, cx):
        r = self.db.resumo_caixa(cx["id"])
        s = self.perguntar("Dinheiro contado na gaveta (R$):", "", "moeda", 12, "FECHAMENTO DE CAIXA")
        if s is None:
            return
        try:
            inf = ler_moeda(s)
        except ValueError as e:
            self.msg(str(e), "erro")
            return
        dif = inf - r["esperado"]
        situ = "SOBRA" if dif > 0 else "FALTA" if dif < 0 else "CAIXA CONFERE"
        if not self.sim(f"Esperado: {fmt_moeda(r['esperado'])}\nContado:  {fmt_moeda(inf)}\n"
                        f"Diferença: {fmt_moeda(dif)} ({situ})\n\nConfirma o fechamento do caixa?"):
            return
        self.db.fechar_caixa(cx["id"], inf, self.user["id"])
        txt = self.db.texto_resumo_caixa(cx["id"])
        salvar_imprimir(self.db, txt, "caixa", f"fechamento_{cx['id']:06d}.txt")
        self.ver_texto("FECHAMENTO DE CAIXA", txt)

    def historico_caixas(self):
        rows = self.db.q("SELECT c.*, u.nome FROM caixas c JOIN usuarios u ON u.id=c.usuario_id "
                         "ORDER BY c.id DESC LIMIT 500")
        if self.user["nivel"] == "operador":
            rows = [r for r in rows if r["usuario_id"] == self.user["id"]]
        while True:
            linhas = [(f"{r['id']:06d}", r["nome"], fmt_dh(r["aberto_em"]), fmt_dh(r["fechado_em"]), r["status"])
                      for r in rows]
            i, k = self.lista("HISTÓRICO DE CAIXAS", [("Nº", 6, "e"), ("Operador", 0, "e"), ("Abertura", 16, "e"),
                                                      ("Fechamento", 16, "e"), ("Status", 8, "e")], linhas,
                              "ENTER Ver resumo   ESC Volta")
            if i is None:
                return
            txt = self.db.texto_resumo_caixa(rows[i]["id"])
            if self.ver_texto(f"CAIXA {rows[i]['id']:06d}", txt, "F2 Imprimir   ESC Volta", ("F2",)) == "F2":
                salvar_imprimir(self.db, txt, "caixa", f"caixa_{rows[i]['id']:06d}_reimpressao.txt")

    def consultar_vendas(self):
        s = self.perguntar("Data (dd/mm/aaaa):", dt.date.today().strftime("%d/%m/%Y"), "data", 10, "CONSULTAR VENDAS")
        if not s:
            return
        try:
            d = ler_data(s).isoformat()
        except ValueError as e:
            self.msg(str(e), "erro")
            return
        sel = 0
        while True:
            rows = self.db.q("SELECT v.*, u.nome op, c.nome cli FROM vendas v LEFT JOIN usuarios u ON u.id=v.usuario_id"
                             " LEFT JOIN clientes c ON c.id=v.cliente_id WHERE substr(v.data,1,10)=? ORDER BY v.id DESC",
                             (d,))
            linhas = [(f"{r['id']:06d}", r["data"][11:16], r["op"] or "", r["cli"] or "", fmt_moeda(r["total"], False),
                       r["status"]) for r in rows]
            tot = sum(r["total"] for r in rows if r["status"] == "FINALIZADA")
            i, k = self.lista(f"VENDAS DE {fmt_data(d)}  -  Total: {fmt_moeda(tot)}",
                              [("Nº", 6, "e"), ("Hora", 5, "e"), ("Operador", 16, "e"), ("Cliente", 0, "e"),
                               ("Total", 11, "d"), ("Status", 10, "e")], linhas,
                              "ENTER Ver cupom (reimprimir / cancelar)   ESC Volta", sel=sel)
            if i is None:
                return
            sel = i
            vid = rows[i]["id"]
            txt = self.db.texto_cupom(vid)
            k = self.ver_texto(f"VENDA {vid:06d}", txt, "F2 Reimprimir   F8 Cancelar venda   ESC Volta", ("F2", "F8"))
            if k == "F2":
                _, erro = salvar_imprimir(self.db, txt, f"{dt.date.today():%Y-%m}", f"venda_{vid:06d}_2via.txt")
                self.msg("2ª via gerada." + (f"\nFalha ao imprimir: {erro}" if erro else ""))
            elif k == "F8":
                if rows[i]["status"] != "FINALIZADA":
                    self.msg("Esta venda já está cancelada.", "erro")
                    continue
                if not self.sim(f"CANCELAR a venda nº {vid:06d} de {fmt_moeda(rows[i]['total'])}?\n"
                                "Os produtos voltarão ao estoque."):
                    continue
                uid = self.autorizar("Cancelar venda finalizada")
                if not uid:
                    continue
                mot = self.perguntar("Motivo:", "", "texto", 30, "MOTIVO DO CANCELAMENTO")
                if mot is None:
                    continue
                try:
                    self.db.cancelar_venda(vid, uid, mot)
                    self.msg(f"Venda {vid:06d} cancelada.\nATENÇÃO: devolva o valor ao cliente se já foi pago.")
                except ValueError as e:
                    self.msg(str(e), "erro")

    # =========================================================== PRODUTOS
    def escolher_produto(self, titulo="ESCOLHA O PRODUTO"):
        rows = self.db.q("SELECT * FROM produtos WHERE ativo=1 ORDER BY descricao")
        linhas = [(p["codigo"], p["descricao"], p["unidade"], fmt_moeda(p["preco"], False),
                   fmt_qtd(p["estoque"], p["unidade"])) for p in rows]
        i, _ = self.lista(titulo, [("Código", 13, "e"), ("Descrição", 0, "e"), ("Un", 3, "e"),
                                   ("Preço", 10, "d"), ("Estoque", 10, "d")], linhas,
                          "Digite para buscar   ENTER Seleciona   ESC Volta")
        return rows[i] if i is not None else None

    def produtos(self):
        sel = 0
        while True:
            rows = self.db.q("SELECT * FROM produtos WHERE ativo=1 ORDER BY descricao")
            linhas = [(p["codigo"], p["ean"] or "", p["descricao"], p["unidade"], fmt_moeda(p["custo"], False),
                       fmt_moeda(p["preco"], False), fmt_qtd(p["estoque"], p["unidade"])) for p in rows]
            i, k = self.lista("CADASTRO DE PRODUTOS",
                              [("Código", 8, "e"), ("EAN", 13, "e"), ("Descrição", 0, "e"), ("Un", 3, "e"),
                               ("Custo", 9, "d"), ("Preço", 9, "d"), ("Estoque", 9, "d")], linhas,
                              "ENTER Editar  INS Novo  DEL Desativar  F5 Importar  F6 Exportar  ESC Volta",
                              saidas=("INS", "F3", "DEL", "F5", "F6"), sel=sel)
            if k == "ESC":
                return
            sel = i if i is not None else 0
            if k in ("INS", "F3"):
                self.produto_form(None)
            elif k == "ENTER" and i is not None:
                self.produto_form(rows[i])
            elif k == "DEL" and i is not None:
                if self.sim(f"Desativar o produto?\n{rows[i]['descricao']}\n(o histórico de vendas é mantido)"):
                    self.db.x("UPDATE produtos SET ativo=0 WHERE id=?", (rows[i]["id"],))
                    self.db.commit()
                    self.db.log(self.user["id"], "DESATIVAR PRODUTO", rows[i]["descricao"])
            elif k == "F5":
                self.importar_produtos()
            elif k == "F6":
                self.exportar_csv("produtos", ["codigo", "ean", "descricao", "unidade", "custo", "preco", "estoque",
                                               "estoque_min"],
                                  [(p["codigo"], p["ean"], p["descricao"], p["unidade"], fmt_moeda(p["custo"], False),
                                    fmt_moeda(p["preco"], False), fmt_qtd(p["estoque"], p["unidade"]),
                                    fmt_qtd(p["estoque_min"], p["unidade"])) for p in rows])

    def produto_form(self, p):
        novo = p is None
        campos = [
            {"nome": "codigo", "rotulo": "Código interno (vazio=auto)", "valor": "" if novo else p["codigo"], "larg": 14},
            {"nome": "ean", "rotulo": "Código de barras (EAN)", "valor": "" if novo else p["ean"], "larg": 14},
            {"nome": "descricao", "rotulo": "Descrição", "valor": "" if novo else p["descricao"], "larg": 40},
            {"nome": "unidade", "rotulo": "Unidade (UN, KG, CX, PCT, L)", "valor": "UN" if novo else p["unidade"],
             "larg": 4},
            {"nome": "custo", "rotulo": "Preço de custo (R$)", "valor": "" if novo else fmt_moeda(p["custo"], False),
             "modo": "moeda", "larg": 12},
            {"nome": "preco", "rotulo": "Preço de venda (R$)", "valor": "" if novo else fmt_moeda(p["preco"], False),
             "modo": "moeda", "larg": 12},
            {"nome": "estoque_min", "rotulo": "Estoque mínimo", "valor": "0" if novo else
             fmt_qtd(p["estoque_min"], p["unidade"]), "modo": "qtd", "larg": 10},
        ]
        if novo:
            campos.append({"nome": "estoque", "rotulo": "Estoque inicial", "valor": "0", "modo": "qtd", "larg": 10})

        def ok(v):
            cod = v["codigo"].strip() or self.db.proximo_codigo()
            desc = v["descricao"].strip().upper()
            if not desc:
                raise ValueError("Informe a descrição.")
            un = v["unidade"].strip().upper() or "UN"
            if len(un) > 3:
                raise ValueError("Unidade deve ter até 3 letras.")
            custo, preco = ler_moeda(v["custo"]), ler_moeda(v["preco"])
            if preco < 0 or custo < 0:
                raise ValueError("Preços não podem ser negativos.")
            emin = ler_qtd(v["estoque_min"])
            ean = v["ean"].strip()
            if ean:
                dup = self.db.q1("SELECT descricao FROM produtos WHERE ean=? AND ativo=1 AND id<>?",
                                 (ean, 0 if novo else p["id"]))
                if dup:
                    raise ValueError(f"EAN já usado em: {dup['descricao']}")
            if novo:
                est = ler_qtd(v.get("estoque", "0"))
                pid = self.db.x("INSERT INTO produtos(codigo,ean,descricao,unidade,custo,preco,estoque_min) "
                                "VALUES(?,?,?,?,?,?,?)", (cod, ean, desc, un, custo, preco, emin))
                self.db.commit()
                if est:
                    self.db.mov_estoque(pid, "ENTRADA", est, custo, "Estoque inicial", self.user["id"])
                self.db.log(self.user["id"], "NOVO PRODUTO", f"{cod} {desc}")
            else:
                self.db.x("UPDATE produtos SET codigo=?,ean=?,descricao=?,unidade=?,custo=?,preco=?,estoque_min=? "
                          "WHERE id=?", (cod, ean, desc, un, custo, preco, emin, p["id"]))
                self.db.commit()
                if preco != p["preco"]:
                    self.db.log(self.user["id"], "ALTERAR PREÇO",
                                f"{desc}: {fmt_moeda(p['preco'])} -> {fmt_moeda(preco)}")
            return True
        self.form_ok("NOVO PRODUTO" if novo else "EDITAR PRODUTO", campos, ok)

    def importar_produtos(self):
        pastas = [BASE, os.path.join(os.path.expanduser("~"), "Downloads")]
        achados = []
        for pasta in pastas:
            try:
                for f in sorted(os.listdir(pasta)):
                    if f.lower().endswith(".csv"):
                        achados.append(os.path.join(pasta, f))
            except OSError:
                pass
        if achados:
            linhas = [(os.path.basename(c), "Pasta do PDV" if os.path.dirname(c) == BASE else "Downloads")
                      for c in achados]
            i, k = self.lista("IMPORTAR PRODUTOS - escolha o arquivo CSV", [("Arquivo", 0, "e"), ("Local", 14, "e")],
                              linhas, "ENTER Importar   F2 Digitar outro caminho   ESC Volta", saidas=("F2",))
            if k == "ESC":
                return
            nome = achados[i] if k == "ENTER" else None
        else:
            nome = None
        if nome is None:
            nome = self.perguntar("Arquivo CSV:", os.path.join(BASE, "produtos.csv"), "texto", 40, "IMPORTAR PRODUTOS")
            if not nome:
                return
            nome = nome.strip().strip('"')
        if not os.path.exists(nome):
            self.msg("Arquivo não encontrado.\n\nColunas esperadas (separadas por ; ou ,):\n"
                     "codigo;ean;descricao;unidade;custo;preco;estoque;estoque_min", "erro")
            return
        with open(nome, encoding="utf-8-sig", errors="replace") as f:
            amostra = f.read(4096)
            f.seek(0)
            sep = ";" if amostra.count(";") >= amostra.count(",") else ","
            rd = csv.DictReader(f, delimiter=sep)
            novos = atual = erros = 0
            for ln in rd:
                ln = {(k or "").strip().lower(): (v or "").strip() for k, v in ln.items()}
                try:
                    desc = ln.get("descricao", "").upper()
                    if not desc:
                        raise ValueError
                    cod = ln.get("codigo") or self.db.proximo_codigo()
                    un = (ln.get("unidade") or "UN").upper()[:3]
                    custo, preco = ler_moeda(ln.get("custo", "")), ler_moeda(ln.get("preco", ""))
                    emin = ler_qtd(ln.get("estoque_min", ""))
                    ex = self.db.q1("SELECT * FROM produtos WHERE codigo=?", (cod,))
                    if ex:
                        self.db.x("UPDATE produtos SET ean=?,descricao=?,unidade=?,custo=?,preco=?,estoque_min=?,ativo=1"
                                  " WHERE id=?", (ln.get("ean", ""), desc, un, custo, preco, emin, ex["id"]))
                        self.db.commit()
                        atual += 1
                    else:
                        pid = self.db.x("INSERT INTO produtos(codigo,ean,descricao,unidade,custo,preco,estoque_min) "
                                        "VALUES(?,?,?,?,?,?,?)", (cod, ln.get("ean", ""), desc, un, custo, preco, emin))
                        self.db.commit()
                        est = ler_qtd(ln.get("estoque", ""))
                        if est:
                            self.db.mov_estoque(pid, "ENTRADA", est, custo, "Importação CSV", self.user["id"])
                        novos += 1
                except (ValueError, sqlite3.Error):
                    self.db.c.rollback()
                    erros += 1
        self.db.log(self.user["id"], "IMPORTAR PRODUTOS", f"{novos} novos, {atual} atualizados, {erros} erros")
        self.msg(f"Importação concluída.\n\nNovos: {novos}\nAtualizados: {atual}\nLinhas com erro: {erros}")

    # =========================================================== ESTOQUE
    def menu_estoque(self):
        sel = 0
        itens = [("1", "Entrada de mercadoria (compra)"), ("2", "Ajuste de estoque (inventário)"),
                 ("3", "Perda / quebra / vencimento"), ("4", "Movimentações de um produto"),
                 ("5", "Produtos com estoque baixo"), ("0", "Voltar")]
        while True:
            self.fundo("ESTOQUE", "ESC Volta")
            k = self.menu("ESTOQUE", itens, sel)
            if k in (None, "0"):
                return
            sel = int(k) - 1
            if k == "5":
                self.rel_estoque_baixo()
                continue
            p = self.escolher_produto()
            if not p:
                continue
            if k == "1":
                self.entrada_mercadoria(p)
            elif k == "2":
                s = self.perguntar(f"Atual {fmt_qtd(p['estoque'], p['unidade'])}. Quantidade contada:", "", "qtd", 10,
                                   p["descricao"][:40])
                if not s:
                    continue
                try:
                    nova = ler_qtd(s)
                except ValueError as e:
                    self.msg(str(e), "erro")
                    continue
                dif = round(nova - p["estoque"], 3)
                if dif == 0:
                    self.msg("Estoque já confere. Nada alterado.")
                    continue
                mot = self.perguntar("Motivo:", "Inventário", "texto", 30, "AJUSTE DE ESTOQUE") or "Inventário"
                self.db.mov_estoque(p["id"], "AJUSTE", dif, p["custo"], mot, self.user["id"])
                self.msg(f"Estoque ajustado para {fmt_qtd(nova, p['unidade'])} (diferença {fmt_qtd(dif, p['unidade'])}).")
            elif k == "3":
                v = self.formulario(f"PERDA - {p['descricao'][:40]}", [
                    {"nome": "qtd", "rotulo": "Quantidade perdida", "modo": "qtd", "larg": 10},
                    {"nome": "motivo", "rotulo": "Motivo (vencido, quebra...)", "larg": 30}])
                if not v:
                    continue
                try:
                    q = ler_qtd(v["qtd"])
                    if q <= 0:
                        raise ValueError("Quantidade deve ser maior que zero.")
                except ValueError as e:
                    self.msg(str(e), "erro")
                    continue
                self.db.mov_estoque(p["id"], "PERDA", -q, p["custo"], v["motivo"], self.user["id"])
                self.msg(f"Perda registrada. Prejuízo estimado: {fmt_moeda(valor_item(q, p['custo']))}")
            elif k == "4":
                rows = self.db.q("SELECT m.*, u.nome FROM mov_estoque m LEFT JOIN usuarios u ON u.id=m.usuario_id "
                                 "WHERE produto_id=? ORDER BY m.id DESC", (p["id"],))
                self.lista(f"MOVIMENTAÇÕES - {p['descricao'][:40]}  (atual: {fmt_qtd(p['estoque'], p['unidade'])})",
                           [("Data", 16, "e"), ("Tipo", 8, "e"), ("Qtd", 10, "d"), ("Custo", 10, "d"),
                            ("Observação", 0, "e"), ("Usuário", 14, "e")],
                           [(fmt_dh(r["data"]), r["tipo"], fmt_qtd(r["qtd"], p["unidade"]),
                             fmt_moeda(r["custo"], False), r["obs"], r["nome"] or "") for r in rows])

    def entrada_mercadoria(self, p):
        campos = [
            {"nome": "qtd", "rotulo": "Quantidade recebida", "modo": "qtd", "larg": 10},
            {"nome": "custo", "rotulo": "Custo unitário (R$)", "valor": fmt_moeda(p["custo"], False), "modo": "moeda",
             "larg": 12},
            {"nome": "preco", "rotulo": "Preço de venda (R$)", "valor": fmt_moeda(p["preco"], False), "modo": "moeda",
             "larg": 12},
            {"nome": "doc", "rotulo": "Nota fiscal / fornecedor", "larg": 30},
        ]

        def ok(v):
            q = ler_qtd(v["qtd"])
            if q <= 0:
                raise ValueError("Quantidade deve ser maior que zero.")
            return q, ler_moeda(v["custo"]), ler_moeda(v["preco"]), v["doc"]
        r = self.form_ok(f"ENTRADA - {p['descricao'][:40]}", campos, ok)
        if not r:
            return
        q, custo, preco, doc = r
        self.db.mov_estoque(p["id"], "ENTRADA", q, custo, doc or "Compra", self.user["id"])
        self.db.x("UPDATE produtos SET custo=?, preco=? WHERE id=?", (custo, preco, p["id"]))
        self.db.commit()
        margem = pct((preco - custo) * 100 / preco) if preco else "-"
        total = valor_item(q, custo)
        self.msg(f"Entrada registrada.\nNovo estoque: {fmt_qtd(p['estoque'] + q, p['unidade'])}\n"
                 f"Margem sobre a venda: {margem}")
        if total > 0 and self.sim(f"Lançar conta a pagar de {fmt_moeda(total)}?"):
            self.nova_conta_pagar(f"Compra {p['descricao'][:20]} {doc}".strip(), total)

    # =========================================================== CLIENTES / FIADO
    def escolher_cliente(self):
        rows = self.db.q("SELECT c.*, (SELECT COALESCE(SUM(saldo),0) FROM receber r WHERE r.cliente_id=c.id "
                         "AND r.status='ABERTO') saldo FROM clientes c WHERE ativo=1 ORDER BY nome")
        linhas = [(c["nome"], c["cpf"], c["telefone"], fmt_moeda(c["limite"], False), fmt_moeda(c["saldo"], False))
                  for c in rows]
        i, k = self.lista("ESCOLHA O CLIENTE", [("Nome", 0, "e"), ("CPF", 14, "e"), ("Telefone", 15, "e"),
                                                ("Limite", 10, "d"), ("Devendo", 10, "d")], linhas,
                          "Digite para buscar   ENTER Seleciona   INS Novo cliente   ESC Volta", saidas=("INS",))
        if k == "INS":
            cid = self.cliente_form(None)
            return self.db.q1("SELECT * FROM clientes WHERE id=?", (cid,)) if cid else None
        return rows[i] if i is not None else None

    def clientes(self):
        sel = 0
        while True:
            rows = self.db.q("SELECT c.*, (SELECT COALESCE(SUM(saldo),0) FROM receber r WHERE r.cliente_id=c.id "
                             "AND r.status='ABERTO') saldo FROM clientes c WHERE ativo=1 ORDER BY nome")
            linhas = [(c["nome"], c["cpf"], c["telefone"], fmt_moeda(c["limite"], False),
                       fmt_moeda(c["saldo"], False)) for c in rows]
            tot = sum(c["saldo"] for c in rows)
            i, k = self.lista(f"CLIENTES  -  Fiado a receber: {fmt_moeda(tot)}",
                              [("Nome", 0, "e"), ("CPF", 14, "e"), ("Telefone", 15, "e"), ("Limite", 10, "d"),
                               ("Devendo", 10, "d")], linhas,
                              "ENTER Editar  INS Novo  F4 Receber  F5 Extrato  DEL Desativar  ESC Volta",
                              saidas=("INS", "F3", "F4", "F5", "DEL"), sel=sel)
            if k == "ESC":
                return
            sel = i if i is not None else 0
            if k in ("INS", "F3"):
                self.cliente_form(None)
            elif i is None:
                continue
            elif k == "ENTER":
                self.cliente_form(rows[i])
            elif k == "F4":
                self.receber_fiado(rows[i])
            elif k == "F5":
                self.extrato_cliente(rows[i])
            elif k == "DEL":
                if rows[i]["saldo"] > 0:
                    self.msg("Cliente com saldo devedor não pode ser desativado.", "erro")
                elif self.sim(f"Desativar o cliente {rows[i]['nome']}?"):
                    self.db.x("UPDATE clientes SET ativo=0 WHERE id=?", (rows[i]["id"],))
                    self.db.commit()

    def cliente_form(self, c):
        novo = c is None
        gerente = self.user["nivel"] in ("admin", "gerente")
        campos = [
            {"nome": "nome", "rotulo": "Nome", "valor": "" if novo else c["nome"], "larg": 40},
            {"nome": "cpf", "rotulo": "CPF", "valor": "" if novo else c["cpf"], "larg": 14},
            {"nome": "telefone", "rotulo": "Telefone", "valor": "" if novo else c["telefone"], "larg": 15},
            {"nome": "endereco", "rotulo": "Endereço", "valor": "" if novo else c["endereco"], "larg": 40},
            {"nome": "limite", "rotulo": "Limite de fiado (R$)", "valor": "0,00" if novo else
             fmt_moeda(c["limite"], False), "modo": "moeda", "larg": 12, "leitura": not gerente},
        ]

        def ok(v):
            nome = v["nome"].strip().upper()
            if not nome:
                raise ValueError("Informe o nome.")
            lim = ler_moeda(v["limite"])
            if novo:
                cid = self.db.x("INSERT INTO clientes(nome,cpf,telefone,endereco,limite) VALUES(?,?,?,?,?)",
                                (nome, v["cpf"], v["telefone"], v["endereco"], lim))
            else:
                cid = c["id"]
                self.db.x("UPDATE clientes SET nome=?,cpf=?,telefone=?,endereco=?,limite=? WHERE id=?",
                          (nome, v["cpf"], v["telefone"], v["endereco"], lim, cid))
            self.db.commit()
            return cid
        return self.form_ok("NOVO CLIENTE" if novo else "EDITAR CLIENTE", campos, ok)

    def receber_fiado(self, c):
        saldo = self.db.saldo_cliente(c["id"])
        if saldo <= 0:
            self.msg("Este cliente não tem débitos em aberto.")
            return
        s = self.perguntar(f"Devendo {fmt_moeda(saldo)}. Valor recebido:", fmt_moeda(saldo, False), "moeda", 12,
                           f"RECEBER - {c['nome'][:30]}")
        if not s:
            return
        try:
            val = ler_moeda(s)
        except ValueError as e:
            self.msg(str(e), "erro")
            return
        forma = self.menu("FORMA DE RECEBIMENTO", [(str(n), nome) for n, (_, nome) in enumerate(FORMAS[:5], 1)])
        if not forma:
            return
        forma = FORMAS[int(forma) - 1][0]
        cx = self.db.caixa_aberto(self.user["id"])
        if forma == "DIN" and not cx:
            self.msg("Para receber em dinheiro, abra o seu caixa primeiro.", "erro")
            return
        try:
            self.db.receber_cliente(c["id"], val, forma, self.user["id"], cx["id"] if cx else None)
        except ValueError as e:
            self.msg(str(e), "erro")
            return
        novo = self.db.saldo_cliente(c["id"])
        txt = (f"{self.db.cfg('loja_nome').center(40)}\n{'-' * 40}\n{'COMPROVANTE DE PAGAMENTO'.center(40)}\n"
               f"{fmt_dh(agora())}\nCliente: {c['nome']}\n{linha_valor('Valor pago', fmt_moeda(val))}\n"
               f"{linha_valor('Forma', NOME_FORMA[forma])}\n{linha_valor('Saldo restante', fmt_moeda(novo))}\n"
               f"Recebido por: {self.user['nome']}")
        salvar_imprimir(self.db, txt, "fiado", f"receb_{c['id']}_{dt.datetime.now():%Y%m%d_%H%M%S}.txt")
        self.msg(f"Pagamento de {fmt_moeda(val)} registrado.\nSaldo restante: {fmt_moeda(novo)}")

    def extrato_cliente(self, c):
        movs = []
        for r in self.db.q("SELECT * FROM receber WHERE cliente_id=?", (c["id"],)):
            movs.append((r["data"], f"Compra venda nº {r['venda_id'] or 0:06d}", r["valor"], 0))
        for r in self.db.q("SELECT * FROM recebimentos WHERE cliente_id=?", (c["id"],)):
            movs.append((r["data"], f"Pagamento ({NOME_FORMA.get(r['forma'], r['forma'])})", 0, r["valor"]))
        movs.sort()
        saldo = 0
        linhas = []
        for d, desc, deb, cre in movs:
            saldo += deb - cre
            linhas.append((fmt_dh(d), desc, fmt_moeda(deb, False) if deb else "", fmt_moeda(cre, False) if cre else "",
                           fmt_moeda(saldo, False)))
        self.lista(f"EXTRATO - {c['nome'][:30]}  (devendo {fmt_moeda(self.db.saldo_cliente(c['id']))})",
                   [("Data", 16, "e"), ("Descrição", 0, "e"), ("Débito", 10, "d"), ("Crédito", 10, "d"),
                    ("Saldo", 10, "d")], linhas, sel=max(0, len(linhas) - 1))

    # =========================================================== FORNECEDORES / PAGAR
    def menu_fornecedores(self):
        sel = 0
        while True:
            self.fundo("FORNECEDORES E CONTAS A PAGAR", "ESC Volta")
            k = self.menu("FORNECEDORES", [("1", "Cadastro de fornecedores"), ("2", "Contas a pagar"), ("0", "Voltar")],
                          sel)
            if k in (None, "0"):
                return
            sel = int(k) - 1
            if k == "1":
                self.fornecedores()
            else:
                self.contas_pagar()

    def escolher_fornecedor(self):
        rows = self.db.q("SELECT * FROM fornecedores WHERE ativo=1 ORDER BY nome")
        i, k = self.lista("ESCOLHA O FORNECEDOR (ESC = nenhum)", [("Nome", 0, "e"), ("CNPJ", 18, "e"),
                                                                 ("Telefone", 15, "e")],
                          [(f["nome"], f["cnpj"], f["telefone"]) for f in rows])
        return rows[i] if i is not None else None

    def fornecedores(self):
        sel = 0
        while True:
            rows = self.db.q("SELECT * FROM fornecedores WHERE ativo=1 ORDER BY nome")
            i, k = self.lista("FORNECEDORES", [("Nome", 0, "e"), ("CNPJ", 18, "e"), ("Telefone", 15, "e"),
                                               ("Contato", 16, "e")],
                              [(f["nome"], f["cnpj"], f["telefone"], f["contato"]) for f in rows],
                              "ENTER Editar   INS Novo   DEL Desativar   ESC Volta", saidas=("INS", "F3", "DEL"), sel=sel)
            if k == "ESC":
                return
            sel = i if i is not None else 0
            if k in ("INS", "F3") or (k == "ENTER" and i is not None):
                f = None if k != "ENTER" else rows[i]
                campos = [{"nome": n, "rotulo": r, "valor": "" if f is None else f[n], "larg": lg}
                          for n, r, lg in (("nome", "Nome / Razão social", 40), ("cnpj", "CNPJ", 18),
                                           ("telefone", "Telefone", 15), ("contato", "Contato (vendedor)", 30))]

                def ok(v, f=f):
                    if not v["nome"].strip():
                        raise ValueError("Informe o nome.")
                    vals = (v["nome"].strip().upper(), v["cnpj"], v["telefone"], v["contato"])
                    if f is None:
                        self.db.x("INSERT INTO fornecedores(nome,cnpj,telefone,contato) VALUES(?,?,?,?)", vals)
                    else:
                        self.db.x("UPDATE fornecedores SET nome=?,cnpj=?,telefone=?,contato=? WHERE id=?",
                                  vals + (f["id"],))
                    self.db.commit()
                    return True
                self.form_ok("FORNECEDOR", campos, ok)
            elif k == "DEL" and i is not None and self.sim(f"Desativar {rows[i]['nome']}?"):
                self.db.x("UPDATE fornecedores SET ativo=0 WHERE id=?", (rows[i]["id"],))
                self.db.commit()

    def nova_conta_pagar(self, desc="", valor=0):
        f = self.escolher_fornecedor()
        campos = [{"nome": "desc", "rotulo": "Descrição", "valor": desc, "larg": 40},
                  {"nome": "valor", "rotulo": "Valor (R$)", "valor": fmt_moeda(valor, False) if valor else "",
                   "modo": "moeda", "larg": 12},
                  {"nome": "venc", "rotulo": "Vencimento (dd/mm/aaaa)",
                   "valor": (dt.date.today() + dt.timedelta(days=30)).strftime("%d/%m/%Y"), "modo": "data", "larg": 10}]

        def ok(v):
            if not v["desc"].strip():
                raise ValueError("Informe a descrição.")
            val = ler_moeda(v["valor"])
            if val <= 0:
                raise ValueError("Valor deve ser maior que zero.")
            venc = ler_data(v["venc"]).isoformat()
            self.db.x("INSERT INTO pagar(fornecedor_id,descricao,valor,vencimento) VALUES(?,?,?,?)",
                      (f["id"] if f else None, v["desc"].strip(), val, venc))
            self.db.commit()
            return True
        if self.form_ok(f"CONTA A PAGAR - {f['nome'][:30] if f else 'sem fornecedor'}", campos, ok):
            self.msg("Conta a pagar lançada.")

    def contas_pagar(self):
        mostrar_pagas = False
        sel = 0
        while True:
            st = "PAGO" if mostrar_pagas else "ABERTO"
            rows = self.db.q("SELECT p.*, f.nome forn FROM pagar p LEFT JOIN fornecedores f ON f.id=p.fornecedor_id "
                             "WHERE p.status=? ORDER BY p.vencimento", (st,))
            hoje = dt.date.today().isoformat()
            linhas = [(fmt_data(r["vencimento"]), r["forn"] or "-", r["descricao"], fmt_moeda(r["valor"], False),
                       ("VENCIDA" if r["vencimento"] < hoje else "aberta") if st == "ABERTO" else
                       f"pg {fmt_data(r['pago_em'])}") for r in rows]
            tot = sum(r["valor"] for r in rows)
            venc = sum(r["valor"] for r in rows if r["vencimento"] < hoje) if st == "ABERTO" else 0
            tit = (f"CONTAS PAGAS - Total {fmt_moeda(tot)}" if mostrar_pagas else
                   f"CONTAS A PAGAR - Total {fmt_moeda(tot)}  |  Vencidas {fmt_moeda(venc)}")
            i, k = self.lista(tit, [("Vencto", 10, "e"), ("Fornecedor", 20, "e"), ("Descrição", 0, "e"),
                                    ("Valor", 11, "d"), ("Situação", 13, "e")], linhas,
                              "INS Nova  ENTER Marcar como paga  DEL Excluir  F5 Abertas/Pagas  ESC Volta",
                              saidas=("INS", "F3", "DEL", "F5"), sel=sel)
            if k == "ESC":
                return
            sel = i if i is not None else 0
            if k in ("INS", "F3"):
                self.nova_conta_pagar()
            elif k == "F5":
                mostrar_pagas = not mostrar_pagas
                sel = 0
            elif i is None:
                continue
            elif k == "ENTER" and st == "ABERTO":
                if self.sim(f"Marcar como PAGA?\n{rows[i]['descricao']}  {fmt_moeda(rows[i]['valor'])}", True):
                    self.db.x("UPDATE pagar SET status='PAGO', pago_em=? WHERE id=?", (agora(), rows[i]["id"]))
                    self.db.commit()
                    self.db.log(self.user["id"], "PAGAR CONTA", f"{rows[i]['descricao']} {fmt_moeda(rows[i]['valor'])}")
            elif k == "DEL":
                if self.sim(f"EXCLUIR a conta?\n{rows[i]['descricao']}  {fmt_moeda(rows[i]['valor'])}"):
                    self.db.x("DELETE FROM pagar WHERE id=?", (rows[i]["id"],))
                    self.db.commit()
                    self.db.log(self.user["id"], "EXCLUIR CONTA", rows[i]["descricao"])

    # =========================================================== RELATORIOS
    def periodo(self):
        hoje = dt.date.today()
        v = self.formulario("PERÍODO", [
            {"nome": "ini", "rotulo": "Data inicial", "valor": hoje.replace(day=1).strftime("%d/%m/%Y"), "modo": "data",
             "larg": 10},
            {"nome": "fim", "rotulo": "Data final", "valor": hoje.strftime("%d/%m/%Y"), "modo": "data", "larg": 10}])
        if not v:
            return None
        try:
            a, b = ler_data(v["ini"]), ler_data(v["fim"])
        except ValueError as e:
            self.msg(str(e), "erro")
            return None
        if b < a:
            a, b = b, a
        return f"{a.isoformat()} 00:00:00", f"{b.isoformat()} 23:59:59", f"{fmt_data(a)} a {fmt_data(b)}"

    def relatorio(self, titulo, colunas, linhas, nome_csv):
        while True:
            i, k = self.lista(titulo, colunas, linhas, "F6 Exportar para Excel (CSV)   Digite p/ filtrar   ESC Volta",
                              saidas=("F6",))
            if k == "F6":
                self.exportar_csv(nome_csv, [c[0] for c in colunas], linhas)
            elif k == "ESC":
                return

    def menu_relatorios(self):
        sel = 0
        itens = [("1", "Vendas por dia"), ("2", "Vendas por produto (ranking / curva ABC)"),
                 ("3", "Vendas por operador"), ("4", "Vendas por forma de pagamento"),
                 ("5", "Consultar vendas de um dia"), ("6", "Produtos com estoque baixo"),
                 ("7", "Posição e valor do estoque"), ("8", "Fiado em aberto por cliente"),
                 ("9", "Contas a pagar"), ("A", "Log de operações (auditoria)"), ("0", "Voltar")]
        while True:
            self.fundo("RELATÓRIOS", "ESC Volta")
            k = self.menu("RELATÓRIOS", itens, sel)
            if k in (None, "0"):
                return
            sel = [j for j, (kk, _) in enumerate(itens) if kk == k][0]
            if k == "1":
                p = self.periodo()
                if not p:
                    continue
                rows = self.db.q("SELECT substr(data,1,10) d, COUNT(*) n, SUM(total) t, SUM(desconto) ds FROM vendas "
                                 "WHERE status='FINALIZADA' AND data BETWEEN ? AND ? GROUP BY d ORDER BY d", p[:2])
                linhas = [(fmt_data(r["d"]), r["n"], fmt_moeda(r["ds"], False), fmt_moeda(r["t"], False),
                           fmt_moeda(r["t"] // r["n"] if r["n"] else 0, False)) for r in rows]
                n, t = sum(r["n"] for r in rows), sum(r["t"] for r in rows)
                linhas.append(("TOTAL", n, fmt_moeda(sum(r["ds"] for r in rows), False), fmt_moeda(t, False),
                               fmt_moeda(t // n if n else 0, False)))
                self.relatorio(f"VENDAS POR DIA - {p[2]}", [("Data", 10, "e"), ("Vendas", 8, "d"),
                                                            ("Descontos", 12, "d"), ("Total", 14, "d"),
                                                            ("Ticket médio", 14, "d")], linhas, "vendas_por_dia")
            elif k == "2":
                p = self.periodo()
                if not p:
                    continue
                rows = self.db.q("SELECT i.produto_id, MAX(i.descricao) d, MAX(i.un) un, SUM(i.qtd) q, SUM(i.total) t,"
                                 " SUM(i.qtd*i.custo) c FROM venda_itens i JOIN vendas v ON v.id=i.venda_id WHERE "
                                 "v.status='FINALIZADA' AND v.data BETWEEN ? AND ? GROUP BY i.produto_id ORDER BY t DESC",
                                 p[:2])
                tot = sum(r["t"] for r in rows) or 1
                acum = 0
                linhas = []
                for n, r in enumerate(rows, 1):
                    acum += r["t"]
                    pa = acum * 100 / tot
                    custo = int(round(r["c"] or 0))
                    lucro = r["t"] - custo
                    linhas.append((n, r["d"], fmt_qtd(r["q"], r["un"]), fmt_moeda(r["t"], False),
                                   fmt_moeda(lucro, False), pct(lucro * 100 / r["t"]) if r["t"] else "-",
                                   pct(pa), "A" if pa <= 80 else "B" if pa <= 95 else "C"))
                self.relatorio(f"VENDAS POR PRODUTO - {p[2]}", [("#", 4, "d"), ("Produto", 0, "e"), ("Qtd", 9, "d"),
                                                                ("Faturado", 11, "d"), ("Lucro", 10, "d"),
                                                                ("Margem", 7, "d"), ("% Acum", 7, "d"),
                                                                ("ABC", 3, "e")], linhas, "vendas_por_produto")
            elif k == "3":
                p = self.periodo()
                if not p:
                    continue
                rows = self.db.q("SELECT u.nome, COUNT(*) n, SUM(v.total) t, SUM(v.desconto) ds FROM vendas v JOIN "
                                 "usuarios u ON u.id=v.usuario_id WHERE v.status='FINALIZADA' AND v.data BETWEEN ? "
                                 "AND ? GROUP BY u.id ORDER BY t DESC", p[:2])
                canc = {r["nome"]: r["n"] for r in self.db.q(
                    "SELECT u.nome, COUNT(*) n FROM vendas v JOIN usuarios u ON u.id=v.usuario_id WHERE "
                    "v.status='CANCELADA' AND v.data BETWEEN ? AND ? GROUP BY u.id", p[:2])}
                linhas = [(r["nome"], r["n"], canc.get(r["nome"], 0), fmt_moeda(r["ds"], False),
                           fmt_moeda(r["t"], False), fmt_moeda(r["t"] // r["n"], False)) for r in rows]
                self.relatorio(f"VENDAS POR OPERADOR - {p[2]}", [("Operador", 0, "e"), ("Vendas", 7, "d"),
                                                                 ("Cancel.", 7, "d"), ("Descontos", 11, "d"),
                                                                 ("Total", 13, "d"), ("Ticket", 10, "d")],
                               linhas, "vendas_por_operador")
            elif k == "4":
                p = self.periodo()
                if not p:
                    continue
                rows = self.db.q("SELECT p.forma, COUNT(DISTINCT p.venda_id) n, SUM(p.valor-p.troco) t FROM venda_pag p"
                                 " JOIN vendas v ON v.id=p.venda_id WHERE v.status='FINALIZADA' AND v.data BETWEEN ? "
                                 "AND ? GROUP BY p.forma ORDER BY t DESC", p[:2])
                tot = sum(r["t"] for r in rows) or 1
                linhas = [(NOME_FORMA.get(r["forma"], r["forma"]), r["n"], fmt_moeda(r["t"], False),
                           pct(r["t"] * 100 / tot)) for r in rows]
                linhas.append(("TOTAL", "", fmt_moeda(sum(r["t"] for r in rows), False), "100%"))
                self.relatorio(f"VENDAS POR FORMA DE PAGAMENTO - {p[2]}", [("Forma", 0, "e"), ("Vendas", 8, "d"),
                                                                           ("Total", 14, "d"), ("%", 7, "d")],
                               linhas, "vendas_por_forma")
            elif k == "5":
                self.consultar_vendas()
            elif k == "6":
                self.rel_estoque_baixo()
            elif k == "7":
                rows = self.db.q("SELECT * FROM produtos WHERE ativo=1 ORDER BY descricao")
                linhas = [(r["codigo"], r["descricao"], fmt_qtd(r["estoque"], r["unidade"]), r["unidade"],
                           fmt_moeda(r["custo"], False), fmt_moeda(valor_item(max(0, r["estoque"]), r["custo"]), False),
                           fmt_moeda(valor_item(max(0, r["estoque"]), r["preco"]), False)) for r in rows]
                tc = sum(valor_item(max(0, r["estoque"]), r["custo"]) for r in rows)
                tv = sum(valor_item(max(0, r["estoque"]), r["preco"]) for r in rows)
                linhas.append(("", "TOTAL", "", "", "", fmt_moeda(tc, False), fmt_moeda(tv, False)))
                self.relatorio(f"POSIÇÃO DO ESTOQUE - Custo {fmt_moeda(tc)} | Venda {fmt_moeda(tv)}",
                               [("Código", 8, "e"), ("Descrição", 0, "e"), ("Estoque", 9, "d"), ("Un", 3, "e"),
                                ("Custo un", 9, "d"), ("Total custo", 12, "d"), ("Total venda", 12, "d")],
                               linhas, "posicao_estoque")
            elif k == "8":
                rows = self.db.q("SELECT c.nome, c.telefone, SUM(r.saldo) s, MIN(r.data) d FROM receber r JOIN clientes"
                                 " c ON c.id=r.cliente_id WHERE r.status='ABERTO' GROUP BY c.id ORDER BY s DESC")
                hoje = dt.date.today()
                linhas = [(r["nome"], r["telefone"], fmt_moeda(r["s"], False), fmt_data(r["d"]),
                           (hoje - dt.date.fromisoformat(r["d"][:10])).days) for r in rows]
                self.relatorio(f"FIADO EM ABERTO - Total {fmt_moeda(sum(r['s'] for r in rows))}",
                               [("Cliente", 0, "e"), ("Telefone", 15, "e"), ("Devendo", 11, "d"),
                                ("Desde", 10, "e"), ("Dias", 5, "d")], linhas, "fiado_aberto")
            elif k == "9":
                self.contas_pagar()
            elif k == "A":
                if self.user["nivel"] != "admin":
                    self.msg("Somente o administrador.", "erro")
                    continue
                rows = self.db.q("SELECT l.*, u.login FROM log l LEFT JOIN usuarios u ON u.id=l.usuario_id "
                                 "ORDER BY l.id DESC LIMIT 2000")
                self.relatorio("LOG DE OPERAÇÕES (últimas 2000)", [("Data", 16, "e"), ("Usuário", 10, "e"),
                                                                   ("Ação", 18, "e"), ("Detalhe", 0, "e")],
                               [(fmt_dh(r["data"]), r["login"] or "", r["acao"], r["detalhe"] or "") for r in rows],
                               "log")

    def rel_estoque_baixo(self):
        rows = self.db.q("SELECT * FROM produtos WHERE ativo=1 AND (estoque<=estoque_min OR estoque<=0) "
                         "ORDER BY descricao")
        linhas = [(r["codigo"], r["descricao"], fmt_qtd(r["estoque"], r["unidade"]),
                   fmt_qtd(r["estoque_min"], r["unidade"]), r["unidade"]) for r in rows]
        self.relatorio("PRODUTOS COM ESTOQUE BAIXO / ZERADO", [("Código", 8, "e"), ("Descrição", 0, "e"),
                                                              ("Atual", 9, "d"), ("Mínimo", 9, "d"), ("Un", 3, "e")],
                       linhas, "estoque_baixo")

    # =========================================================== USUARIOS
    def usuarios(self):
        sel = 0
        while True:
            rows = self.db.q("SELECT * FROM usuarios ORDER BY ativo DESC, nome")
            i, k = self.lista("USUÁRIOS", [("Nome", 0, "e"), ("Login", 15, "e"), ("Nível", 10, "e"), ("Ativo", 5, "e")],
                              [(u["nome"], u["login"], u["nivel"], "Sim" if u["ativo"] else "Não") for u in rows],
                              "ENTER Editar   INS Novo   F4 Redefinir senha   ESC Volta", saidas=("INS", "F3", "F4"),
                              sel=sel)
            if k == "ESC":
                return
            sel = i if i is not None else 0
            if k in ("INS", "F3"):
                def ok(v):
                    login = v["login"].strip().lower()
                    if not v["nome"].strip() or not login:
                        raise ValueError("Informe nome e login.")
                    if v["nivel"] not in NIVEIS:
                        raise ValueError("Nível deve ser: admin, gerente ou operador.")
                    if len(v["senha"]) < 4:
                        raise ValueError("Senha com pelo menos 4 caracteres.")
                    self.db.x("INSERT INTO usuarios(nome,login,senha,nivel) VALUES(?,?,?,?)",
                              (v["nome"].strip(), login, hash_senha(v["senha"]), v["nivel"]))
                    self.db.commit()
                    self.db.log(self.user["id"], "NOVO USUARIO", login)
                    return True
                self.form_ok("NOVO USUÁRIO", [
                    {"nome": "nome", "rotulo": "Nome", "larg": 30},
                    {"nome": "login", "rotulo": "Login", "larg": 15},
                    {"nome": "senha", "rotulo": "Senha", "modo": "senha", "larg": 15},
                    {"nome": "nivel", "rotulo": "Nível (admin/gerente/operador)", "valor": "operador", "larg": 10}], ok)
            elif i is None:
                continue
            elif k == "ENTER":
                u = rows[i]

                def ok(v, u=u):
                    if v["nivel"] not in NIVEIS:
                        raise ValueError("Nível deve ser: admin, gerente ou operador.")
                    ativo = 1 if v["ativo"].upper().startswith("S") else 0
                    if u["nivel"] == "admin" and (v["nivel"] != "admin" or not ativo):
                        n = self.db.q1("SELECT COUNT(*) n FROM usuarios WHERE nivel='admin' AND ativo=1")["n"]
                        if n <= 1:
                            raise ValueError("Deve existir pelo menos um administrador ativo.")
                    self.db.x("UPDATE usuarios SET nome=?, nivel=?, ativo=? WHERE id=?",
                              (v["nome"].strip(), v["nivel"], ativo, u["id"]))
                    self.db.commit()
                    return True
                self.form_ok(f"EDITAR USUÁRIO - {u['login']}", [
                    {"nome": "nome", "rotulo": "Nome", "valor": u["nome"], "larg": 30},
                    {"nome": "nivel", "rotulo": "Nível (admin/gerente/operador)", "valor": u["nivel"], "larg": 10},
                    {"nome": "ativo", "rotulo": "Ativo (S/N)", "valor": "S" if u["ativo"] else "N", "modo": "sn",
                     "larg": 2}], ok)
            elif k == "F4":
                s = self.perguntar("Nova senha:", "", "senha", 15, f"REDEFINIR SENHA - {rows[i]['login']}")
                if s:
                    if len(s) < 4:
                        self.msg("Senha com pelo menos 4 caracteres.", "erro")
                        continue
                    self.db.x("UPDATE usuarios SET senha=? WHERE id=?", (hash_senha(s), rows[i]["id"]))
                    self.db.commit()
                    self.db.log(self.user["id"], "REDEFINIR SENHA", rows[i]["login"])
                    self.msg("Senha redefinida.")

    # =========================================================== CONFIG
    def form_config(self, titulo, defs):
        campos = [{"nome": k, "rotulo": r, "valor": self.db.cfg(k), "larg": lg, "modo": m} for k, r, lg, m in defs]

        def ok(v):
            for k, _, _, m in defs:
                val = v[k].strip()
                if m == "sn" and val not in ("S", "N"):
                    raise ValueError("Use S ou N.")
                if k == "desconto_max":
                    float(val.replace(",", ".") or 0)
                if k == "balanca_digitos_codigo" and val not in ("4", "5", "6"):
                    raise ValueError("Dígitos do código: 4, 5 ou 6.")
                if k == "balanca_tipo" and val not in ("preco", "peso"):
                    raise ValueError("Tipo da etiqueta: preco ou peso.")
            for k in v:
                self.db.set_cfg(k, v[k].strip())
            return True
        if self.form_ok(titulo, campos, ok):
            self.db.log(self.user["id"], "CONFIG", titulo)
            self.msg("Configurações gravadas.")

    def menu_config(self):
        sel = 0
        itens = [("1", "Dados da loja (cabeçalho do cupom)"), ("2", "Impressão do cupom"),
                 ("3", "Regras de operação"), ("4", "Balança (etiquetas com preço/peso)"),
                 ("5", "Fazer backup agora"), ("6", "Imprimir cupom de teste"), ("0", "Voltar")]
        while True:
            self.fundo("CONFIGURAÇÕES", "ESC Volta")
            k = self.menu("CONFIGURAÇÕES", itens, sel)
            if k in (None, "0"):
                return
            sel = int(k) - 1
            if k == "1":
                self.form_config("DADOS DA LOJA", [("loja_nome", "Nome da loja", 40, "texto"),
                                                   ("loja_cnpj", "CNPJ", 18, "texto"),
                                                   ("loja_endereco", "Endereço", 40, "texto"),
                                                   ("loja_telefone", "Telefone", 15, "texto"),
                                                   ("cupom_rodape", "Mensagem do rodapé", 40, "texto")])
            elif k == "2":
                self.msg("IMPRESSORA - opções do campo destino:\n\n"
                         "(vazio)   só salva o cupom na pasta 'cupons'\n"
                         "PADRAO    manda para a impressora padrão do Windows\n"
                         "LPT1      impressora na porta paralela/USB virtual\n"
                         "\\\\PC\\NOME  impressora térmica compartilhada (modo RAW)\n\n"
                         "'Cortar papel' = S envia o comando de guilhotina (ESC/POS).")
                self.form_config("IMPRESSÃO", [("impressora", "Destino da impressão", 30, "texto"),
                                               ("cortar_papel", "Cortar papel (S/N)", 2, "sn")])
            elif k == "3":
                self.form_config("REGRAS DE OPERAÇÃO", [
                    ("desconto_max", "Desconto máx. sem gerente (%)", 6, "qtd"),
                    ("cancelar_exige_gerente", "Cancelamento exige gerente (S/N)", 2, "sn"),
                    ("bloquear_estoque_negativo", "Bloquear venda sem estoque (S/N)", 2, "sn")])
            elif k == "4":
                self.msg("ETIQUETA DE BALANÇA (EAN-13)\n\n"
                         "Formato: P + CÓDIGO + VALOR + dígito verificador\n"
                         "Ex. com prefixo 2 e 4 dígitos: 2 0012 0001590 X\n"
                         "  = produto de código 12, valor R$ 15,90 (tipo preco)\n"
                         "  ou 1,590 kg (tipo peso)\n\n"
                         "Cadastre o produto pesável com unidade KG e com o\n"
                         "mesmo código usado na balança.")
                self.form_config("BALANÇA", [("balanca_prefixo", "Prefixo da etiqueta", 2, "int"),
                                             ("balanca_digitos_codigo", "Dígitos do código (4/5/6)", 2, "int"),
                                             ("balanca_tipo", "Valor na etiqueta (preco/peso)", 6, "texto")])
            elif k == "5":
                d = self.db.backup()
                self.db.log(self.user["id"], "BACKUP", d)
                self.msg(f"Backup gerado em:\n{d}\n\nPara restaurar: feche o sistema, copie o backup\n"
                         "para a pasta do sistema com o nome pdv.db.")
            elif k == "6":
                txt = (f"{self.db.cfg('loja_nome').center(40)}\n{'-' * 40}\n{'TESTE DE IMPRESSÃO'.center(40)}\n"
                       f"{fmt_dh(agora())}\n{'1234567890' * 4}\nÁÉÍÓÚ ÇÃÕ áéíóú çãõ\n{'-' * 40}")
                cam, erro = salvar_imprimir(self.db, txt, "teste", "teste.txt")
                self.msg(f"Teste salvo em:\n{cam}" + (f"\n\nERRO na impressora: {erro}" if erro else
                                                     "\n\nEnviado ao destino configurado." if self.db.cfg("impressora")
                                                     else "\n\n(nenhuma impressora configurada)"))


# =============================================================================
#  INICIO
# =============================================================================


def principal(scr):
    db = Banco()
    try:
        db.backup(auto=True)
    except Exception:  # noqa: BLE001
        pass
    t = Tela(scr, db)
    t.checar_tamanho()
    while t.tela_login():
        t.menu_principal()


def iniciar():
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    if os.name == "nt":
        os.system("title PDV Mercadinho")
    curses.wrapper(principal)


if __name__ == "__main__":
    iniciar()
