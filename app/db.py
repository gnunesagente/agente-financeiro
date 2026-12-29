"""Banco SQLite com lançamentos, contas a pagar, vales e histórico de conversa."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS lancamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL,                 -- AAAA-MM-DD (data do gasto/recebimento)
    tipo TEXT NOT NULL CHECK (tipo IN ('saida','entrada')),
    empresa TEXT NOT NULL,              -- RENAN | GNUNES
    categoria TEXT NOT NULL,
    subcategoria TEXT,                  -- ex.: veículo, funcionário, material
    descricao TEXT NOT NULL,
    fornecedor TEXT,                    -- ou cliente, na entrada
    valor REAL NOT NULL,
    forma_pagamento TEXT,
    documento TEXT,                     -- nº NF / cupom / ID Pix
    observacao TEXT,
    criado_por TEXT,
    criado_em TEXT DEFAULT (datetime('now')),
    excluido INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contas_pagar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vencimento TEXT NOT NULL,
    empresa TEXT NOT NULL,
    beneficiario TEXT NOT NULL,
    descricao TEXT,
    valor REAL NOT NULL,
    categoria TEXT,
    codigo_barras TEXT,
    status TEXT DEFAULT 'aberta' CHECK (status IN ('a_confirmar','aberta','paga','cancelada')),
    pago_em TEXT,
    fornecedor_id INTEGER,
    beneficiario_doc TEXT,              -- CPF/CNPJ que aparece no boleto
    alerta TEXT,                        -- ex.: CNPJ do boleto diferente do cadastro
    lancamento_id INTEGER,
    criado_por TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS contas_receber (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vencimento TEXT NOT NULL,
    empresa TEXT NOT NULL,
    cliente TEXT NOT NULL,
    documento TEXT,
    valor REAL NOT NULL,
    status TEXT DEFAULT 'aberta' CHECK (status IN ('aberta','recebida','cancelada')),
    recebido_em TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS vales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL,
    funcionario TEXT NOT NULL,
    valor REAL NOT NULL,
    descontar_em TEXT,                  -- data do pagamento em que será descontado
    descontado INTEGER DEFAULT 0,
    observacao TEXT,
    criado_por TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS fornecedores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT UNIQUE,                 -- WhatsApp (5511...)
    nome TEXT,
    documento TEXT,                     -- CPF ou CNPJ (só números)
    tipo TEXT DEFAULT 'fornecedor',     -- fornecedor | freteiro
    pix TEXT,
    banco TEXT,
    empresa TEXT,                       -- RENAN | GNUNES | AMBAS
    status TEXT DEFAULT 'pendente' CHECK (status IN ('pendente','aprovado','recusado','bloqueado')),
    pedido_alteracao TEXT,              -- JSON com troca de Pix/conta aguardando aprovação
    aprovado_por TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS entregas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL,
    fornecedor_id INTEGER NOT NULL,     -- o freteiro
    descricao TEXT,                     -- endereço / material / cliente
    valor REAL NOT NULL,
    empresa TEXT,
    status TEXT DEFAULT 'confirmada' CHECK (status IN ('a_confirmar','confirmada','fechada','paga')),
    fechamento_id INTEGER,
    criado_por TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS fechamentos_frete (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fornecedor_id INTEGER NOT NULL,
    de TEXT, ate TEXT,
    total REAL,
    status TEXT DEFAULT 'aguardando_aprovacao' CHECK (status IN ('aguardando_aprovacao','enviado','pago','cancelado')),
    conta_pagar_id INTEGER,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS saida_whatsapp (     -- mensagens a enviar (avisos gerados pelas ferramentas)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    para TEXT NOT NULL,
    texto TEXT NOT NULL,
    enviado INTEGER DEFAULT 0,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS pedidos_vale (    -- funcionário pede vale pelo WhatsApp, dono aprova
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fornecedor_id INTEGER NOT NULL,     -- cadastro do funcionário (tabela fornecedores, tipo funcionario)
    valor REAL NOT NULL,
    motivo TEXT,
    status TEXT DEFAULT 'pendente' CHECK (status IN ('pendente','aprovado','recusado','pago','cancelado')),
    valor_aprovado REAL,
    decidido_por TEXT,
    resposta TEXT,
    vale_id INTEGER,
    criado_em TEXT DEFAULT (datetime('now','localtime')),
    decidido_em TEXT
);
CREATE TABLE IF NOT EXISTS mensagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT NOT NULL,
    papel TEXT NOT NULL,                -- user | assistant
    conteudo TEXT NOT NULL,             -- JSON (blocos do Claude)
    wa_id TEXT,
    criado_em TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_msg_waid ON mensagens(wa_id) WHERE wa_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_lanc_data ON lancamentos(data);
CREATE INDEX IF NOT EXISTS idx_cp_venc ON contas_pagar(vencimento, status);
"""


def _conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def conn():
    con = _conn()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        # colunas novas em bancos já existentes
        for col in ("arquivo TEXT", "mime TEXT", "nome_arquivo TEXT"):
            try:
                c.execute(f"ALTER TABLE saida_whatsapp ADD COLUMN {col}")
            except Exception:
                pass


def rows(sql: str, params=()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def execute(sql: str, params=()) -> int:
    with conn() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


# ---------- histórico de conversa ----------
def mensagem_ja_processada(wa_id: str) -> bool:
    return bool(rows("SELECT 1 FROM mensagens WHERE wa_id=?", (wa_id,)))


def salvar_mensagem(numero: str, papel: str, conteudo, wa_id: str | None = None):
    try:
        execute(
            "INSERT INTO mensagens (numero, papel, conteudo, wa_id) VALUES (?,?,?,?)",
            (numero, papel, json.dumps(conteudo, ensure_ascii=False), wa_id),
        )
    except sqlite3.IntegrityError:
        pass


def historico(numero: str, limite: int = 16) -> list[dict]:
    """Últimas mensagens em texto (sem imagens) para dar contexto ao Claude."""
    r = rows(
        "SELECT papel, conteudo FROM mensagens WHERE numero=? ORDER BY id DESC LIMIT ?",
        (numero, limite),
    )
    out = []
    for m in reversed(r):
        conteudo = json.loads(m["conteudo"])
        if isinstance(conteudo, list):  # tira imagens/documentos do histórico (só texto)
            textos = [b.get("text", "") for b in conteudo if b.get("type") == "text"]
            conteudo = "\n".join(t for t in textos if t) or "[anexo enviado]"
        out.append({"role": m["papel"], "content": conteudo})
    # a conversa precisa começar com o usuário
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def hoje() -> str:
    return date.today().isoformat()


def enfileirar(para: str, texto: str, arquivo: str | None = None, mime: str | None = None, nome_arquivo: str | None = None):
    """Mensagem para mandar depois; se tiver arquivo, vai como imagem/documento com o texto de legenda."""
    execute("INSERT INTO saida_whatsapp (para, texto, arquivo, mime, nome_arquivo) VALUES (?,?,?,?,?)",
            (para, texto, arquivo, mime, nome_arquivo))
