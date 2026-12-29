"""Fornecedores e freteiros: cadastro com aprovação, cobranças recebidas e fechamento semanal de fretes."""
import json
import re
from datetime import date, timedelta

from . import config, db
from .tools import brl, hoje

FRETEIRO, FORNECEDOR = "freteiro", "fornecedor"


def so_numeros(s: str | None) -> str:
    return re.sub(r"\D", "", s or "")


def avisar_admins(texto: str):
    for numero in config.ALLOWED:
        db.enfileirar(numero, texto)


def por_numero(numero: str) -> dict | None:
    r = db.rows("SELECT * FROM fornecedores WHERE numero=?", (numero,))
    return r[0] if r else None


def proxima_sexta(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)  # hoje se for sexta


# =============================================================================
# Ferramentas usadas na conversa com FORNECEDOR / NÚMERO DESCONHECIDO
# =============================================================================
TOOLS_EXTERNO_CADASTRO = [{
    "name": "solicitar_cadastro",
    "description": "Envia para aprovação do Renan/Anderson os dados de cadastro que a pessoa mandou. Só chame quando tiver nome, CPF/CNPJ e chave Pix.",
    "input_schema": {"type": "object", "properties": {
        "nome": {"type": "string"}, "documento": {"type": "string"},
        "pix": {"type": "string"}, "banco": {"type": "string"},
        "tipo": {"type": "string", "enum": [FORNECEDOR, FRETEIRO]},
        "observacao": {"type": "string", "description": "o que fornece / serviço"}},
        "required": ["nome", "documento", "pix", "tipo"]},
}]

TOOLS_FORNECEDOR = [
    {
        "name": "registrar_cobranca",
        "description": "Registra nota/boleto/cobrança enviada pelo fornecedor como conta a pagar A CONFIRMAR pelo Renan/Anderson.",
        "input_schema": {"type": "object", "properties": {
            "vencimento": {"type": "string", "description": "AAAA-MM-DD"},
            "valor": {"type": "number"},
            "descricao": {"type": "string", "description": "nº da nota/boleto e o que é"},
            "beneficiario_documento": {"type": "string", "description": "CPF/CNPJ do beneficiário que aparece no boleto/nota"},
            "codigo_barras": {"type": "string"},
            "empresa": {"type": "string", "enum": ["RENAN", "GNUNES"], "description": "pelo CNPJ do pagador na nota/boleto"}},
            "required": ["valor", "descricao"]},
    },
    {
        "name": "registrar_entrega_freteiro",
        "description": "Freteiro informa uma entrega feita. Fica A CONFIRMAR pelo Renan/Anderson.",
        "input_schema": {"type": "object", "properties": {
            "data": {"type": "string"}, "descricao": {"type": "string"}, "valor": {"type": "number"}},
            "required": ["data", "descricao"]},
    },
    {
        "name": "pedir_alteracao_dados",
        "description": "O fornecedor quer trocar Pix/banco/dados. NÃO altera: envia para aprovação dos donos.",
        "input_schema": {"type": "object", "properties": {"novos_dados": {"type": "object"}, "motivo": {"type": "string"}},
                         "required": ["novos_dados"]},
    },
]


def _solicitar_cadastro(a, numero):
    f = por_numero(numero)
    if f and f["status"] == "aprovado":
        return {"ok": False, "erro": "já cadastrado"}
    dados = (a["nome"], so_numeros(a["documento"]), a["tipo"], a["pix"], a.get("banco"))
    if f:
        db.execute("UPDATE fornecedores SET nome=?, documento=?, tipo=?, pix=?, banco=?, status='pendente' WHERE id=?", (*dados, f["id"]))
        fid = f["id"]
    else:
        fid = db.execute("INSERT INTO fornecedores (numero,nome,documento,tipo,pix,banco) VALUES (?,?,?,?,?,?)", (numero, *dados))
    avisar_admins(
        f"🆕 *Pedido de cadastro #{fid}* ({a['tipo']})\n"
        f"Nome: {a['nome']}\nCPF/CNPJ: {a['documento']}\nPix: {a['pix']}\nBanco: {a.get('banco') or '-'}\n"
        f"WhatsApp: +{numero}\nObs.: {a.get('observacao') or '-'}\n\n"
        f"Responda *aprovar {fid}* ou *recusar {fid}*.")
    return {"ok": True, "cadastro_id": fid, "status": "aguardando aprovação"}


def _registrar_cobranca(a, numero):
    f = por_numero(numero)
    doc_boleto = so_numeros(a.get("beneficiario_documento"))
    alerta = None
    if doc_boleto and f.get("documento") and doc_boleto != f["documento"]:
        alerta = f"CPF/CNPJ do boleto ({doc_boleto}) diferente do cadastro ({f['documento']})"
    cid = db.execute(
        """INSERT INTO contas_pagar (vencimento,empresa,beneficiario,descricao,valor,categoria,codigo_barras,
           status,fornecedor_id,beneficiario_doc,alerta,criado_por) VALUES (?,?,?,?,?,?,?,'a_confirmar',?,?,?,?)""",
        (a.get("vencimento") or hoje().isoformat(), a.get("empresa") or (f.get("empresa") or "?"), f["nome"],
         a["descricao"], float(a["valor"]), "frete" if f["tipo"] == FRETEIRO else "material",
         a.get("codigo_barras"), f["id"], doc_boleto or None, alerta, f["nome"]))
    venc = date.fromisoformat(a["vencimento"]).strftime("%d/%m") if a.get("vencimento") else "sem data"
    avisar_admins(
        (f"⚠️ *ATENÇÃO — possível boleto falso:* {alerta}\n" if alerta else "")
        + f"📥 *Cobrança recebida #{cid}* de {f['nome']}\n{a['descricao']}\nValor: {brl(float(a['valor']))} – venc. {venc}\n"
        + f"Responda *confirmar {cid}* para entrar na programação de pagamento.")
    return {"ok": True, "conta_id": cid, "alerta": alerta}


def _registrar_entrega_freteiro(a, numero):
    f = por_numero(numero)
    eid = db.execute("INSERT INTO entregas (data,fornecedor_id,descricao,valor,status,criado_por) VALUES (?,?,?,?, 'a_confirmar', ?)",
                     (a["data"], f["id"], a["descricao"], float(a.get("valor") or 0), f["nome"]))
    return {"ok": True, "entrega_id": eid, "status": "a confirmar pelo financeiro"}


def _pedir_alteracao(a, numero):
    f = por_numero(numero)
    db.execute("UPDATE fornecedores SET pedido_alteracao=? WHERE id=?", (json.dumps(a["novos_dados"], ensure_ascii=False), f["id"]))
    avisar_admins(
        f"⚠️ *{f['nome']} pediu para ALTERAR dados* (Pix/conta)\nAtual: Pix {f['pix']} – {f['banco'] or '-'}\n"
        f"Novo: {json.dumps(a['novos_dados'], ensure_ascii=False)}\nMotivo: {a.get('motivo') or '-'}\n\n"
        f"🔒 Confirme por LIGAÇÃO com o fornecedor antes. Para aceitar responda *aprovar alteracao {f['id']}*.")
    return {"ok": True, "status": "enviado para aprovação"}


EXEC_EXTERNO = {
    "solicitar_cadastro": _solicitar_cadastro,
    "registrar_cobranca": _registrar_cobranca,
    "registrar_entrega_freteiro": _registrar_entrega_freteiro,
    "pedir_alteracao_dados": _pedir_alteracao,
}


def executar_externo(nome, args, numero):
    fn = EXEC_EXTERNO.get(nome)
    if not fn:
        return {"ok": False, "erro": "ferramenta não permitida"}
    try:
        return fn(args or {}, numero)
    except Exception as e:
        return {"ok": False, "erro": str(e)}


# =============================================================================
# Ferramentas dos DONOS (Renan / Grinho)
# =============================================================================
TOOLS_ADMIN = [
    {"name": "listar_cadastros", "description": "Lista fornecedores/freteiros por status (pendente, aprovado, recusado).",
     "input_schema": {"type": "object", "properties": {"status": {"type": "string"}, "tipo": {"type": "string"}}}},
    {"name": "aprovar_cadastro", "description": "Aprova um pedido de cadastro (só quando o Renan/Anderson mandar).",
     "input_schema": {"type": "object", "properties": {"cadastro_id": {"type": "integer"},
                      "empresa": {"type": "string", "enum": ["RENAN", "GNUNES", "AMBAS"]}}, "required": ["cadastro_id"]}},
    {"name": "recusar_cadastro", "description": "Recusa/bloqueia um cadastro.",
     "input_schema": {"type": "object", "properties": {"cadastro_id": {"type": "integer"}}, "required": ["cadastro_id"]}},
    {"name": "cadastrar_fornecedor", "description": "O próprio Renan/Anderson cadastra um fornecedor/freteiro (já aprovado).",
     "input_schema": {"type": "object", "properties": {
         "nome": {"type": "string"}, "numero_whatsapp": {"type": "string", "description": "com DDD, ex.: 11999998888"},
         "documento": {"type": "string"}, "pix": {"type": "string"}, "banco": {"type": "string"},
         "tipo": {"type": "string", "enum": [FORNECEDOR, FRETEIRO]},
         "empresa": {"type": "string", "enum": ["RENAN", "GNUNES", "AMBAS"]}}, "required": ["nome", "tipo"]}},
    {"name": "aprovar_alteracao_dados", "description": "Aceita a troca de Pix/conta pedida pelo fornecedor (só depois de confirmada por ligação).",
     "input_schema": {"type": "object", "properties": {"fornecedor_id": {"type": "integer"}}, "required": ["fornecedor_id"]}},
    {"name": "confirmar_cobrancas", "description": "Confirma cobranças 'a confirmar' (passam para contas a pagar abertas). Pode também ajustar o vencimento.",
     "input_schema": {"type": "object", "properties": {"conta_ids": {"type": "array", "items": {"type": "integer"}},
                      "vencimento": {"type": "string"}}, "required": ["conta_ids"]}},
    {"name": "registrar_entrega", "description": "Registra (ou confirma) entrega feita por freteiro. Use quando o Renan/Anderson informar entregas.",
     "input_schema": {"type": "object", "properties": {
         "freteiro": {"type": "string", "description": "nome do freteiro cadastrado"},
         "data": {"type": "string"}, "descricao": {"type": "string"}, "valor": {"type": "number"},
         "quantidade": {"type": "integer", "description": "número de entregas iguais (padrão 1)"},
         "empresa": {"type": "string", "enum": ["RENAN", "GNUNES"]}}, "required": ["freteiro", "data", "valor"]}},
    {"name": "confirmar_entregas", "description": "Confirma entregas que o freteiro informou (status a_confirmar).",
     "input_schema": {"type": "object", "properties": {"entrega_ids": {"type": "array", "items": {"type": "integer"}}}, "required": ["entrega_ids"]}},
    {"name": "listar_entregas", "description": "Lista entregas por freteiro/período/status.",
     "input_schema": {"type": "object", "properties": {"freteiro": {"type": "string"}, "de": {"type": "string"}, "ate": {"type": "string"}, "status": {"type": "string"}}}},
    {"name": "gerar_fechamento_fretes", "description": "Monta o fechamento semanal de cada freteiro (entregas confirmadas e ainda não fechadas) e manda para aprovação.",
     "input_schema": {"type": "object", "properties": {"de": {"type": "string"}, "ate": {"type": "string"}}}},
    {"name": "aprovar_fechamento_frete", "description": "Aprova o fechamento: envia ao freteiro e programa o pagamento (sexta).",
     "input_schema": {"type": "object", "properties": {"fechamento_ids": {"type": "array", "items": {"type": "integer"}},
                      "data_pagamento": {"type": "string"}}, "required": ["fechamento_ids"]}},
]


def _listar_cadastros(a, autor):
    sql, p = "SELECT id,nome,documento,tipo,pix,banco,empresa,status,numero FROM fornecedores WHERE 1=1", []
    for k in ("status", "tipo"):
        if a.get(k):
            sql += f" AND {k}=?"; p.append(a[k])
    return {"cadastros": db.rows(sql + " ORDER BY status, nome", p)}


def _aprovar_cadastro(a, autor):
    f = db.rows("SELECT * FROM fornecedores WHERE id=?", (a["cadastro_id"],))
    if not f:
        return {"ok": False, "erro": "cadastro não encontrado"}
    f = f[0]
    db.execute("UPDATE fornecedores SET status='aprovado', empresa=coalesce(?,empresa), aprovado_por=? WHERE id=?",
               (a.get("empresa"), autor, f["id"]))
    if f["numero"]:
        db.enfileirar(f["numero"], f"✅ Cadastro aprovado, {f['nome']}! A partir de agora pode enviar notas, boletos"
                                   + (" e o resumo das suas entregas" if f["tipo"] == FRETEIRO else "") + " por aqui.")
    return {"ok": True, "aprovado": f["nome"]}


def _recusar_cadastro(a, autor):
    db.execute("UPDATE fornecedores SET status='recusado' WHERE id=?", (a["cadastro_id"],))
    return {"ok": True}


def _cadastrar_fornecedor(a, autor):
    numero = so_numeros(a.get("numero_whatsapp"))
    if numero and not numero.startswith("55"):
        numero = "55" + numero
    fid = db.execute("""INSERT INTO fornecedores (numero,nome,documento,tipo,pix,banco,empresa,status,aprovado_por)
                        VALUES (?,?,?,?,?,?,?,'aprovado',?)""",
                     (numero or None, a["nome"], so_numeros(a.get("documento")), a["tipo"], a.get("pix"), a.get("banco"), a.get("empresa"), autor))
    return {"ok": True, "fornecedor_id": fid}


def _aprovar_alteracao(a, autor):
    f = db.rows("SELECT * FROM fornecedores WHERE id=?", (a["fornecedor_id"],))
    if not f or not f[0]["pedido_alteracao"]:
        return {"ok": False, "erro": "nenhuma alteração pendente"}
    novos = json.loads(f[0]["pedido_alteracao"])
    campos = {k: v for k, v in novos.items() if k in ("pix", "banco", "nome", "documento")}
    if "documento" in campos:
        campos["documento"] = so_numeros(campos["documento"])
    if campos:
        sets = ", ".join(f"{k}=?" for k in campos)
        db.execute(f"UPDATE fornecedores SET {sets}, pedido_alteracao=NULL WHERE id=?", (*campos.values(), f[0]["id"]))
    return {"ok": True, "alterado": campos}


def _confirmar_cobrancas(a, autor):
    ok = []
    for cid in a["conta_ids"]:
        if a.get("vencimento"):
            db.execute("UPDATE contas_pagar SET vencimento=? WHERE id=?", (a["vencimento"], cid))
        db.execute("UPDATE contas_pagar SET status='aberta' WHERE id=? AND status='a_confirmar'", (cid,))
        ok.append(cid)
    return {"ok": True, "confirmadas": ok}


def _freteiro(nome: str) -> dict | None:
    r = db.rows("SELECT * FROM fornecedores WHERE tipo='freteiro' AND status='aprovado' AND lower(nome) LIKE lower(?)", (f"%{nome.strip()}%",))
    return r[0] if len(r) == 1 else (None if not r else {"ambiguo": [x["nome"] for x in r]})


def _registrar_entrega(a, autor):
    f = _freteiro(a["freteiro"])
    if not f:
        return {"ok": False, "erro": f"freteiro '{a['freteiro']}' não cadastrado/aprovado"}
    if "ambiguo" in f:
        return {"ok": False, "erro": "mais de um freteiro com esse nome", "opcoes": f["ambiguo"]}
    ids = [db.execute("INSERT INTO entregas (data,fornecedor_id,descricao,valor,empresa,status,criado_por) VALUES (?,?,?,?,?,'confirmada',?)",
                      (a["data"], f["id"], a.get("descricao"), float(a["valor"]), a.get("empresa"), autor))
           for _ in range(int(a.get("quantidade") or 1))]
    return {"ok": True, "entregas": ids, "freteiro": f["nome"]}


def _confirmar_entregas(a, autor):
    for eid in a["entrega_ids"]:
        db.execute("UPDATE entregas SET status='confirmada' WHERE id=? AND status='a_confirmar'", (eid,))
    return {"ok": True}


def _listar_entregas(a, autor):
    sql = "SELECT e.*, f.nome freteiro FROM entregas e JOIN fornecedores f ON f.id=e.fornecedor_id WHERE 1=1"
    p = []
    if a.get("freteiro"):
        sql += " AND lower(f.nome) LIKE lower(?)"; p.append(f"%{a['freteiro']}%")
    if a.get("de"):
        sql += " AND e.data>=?"; p.append(a["de"])
    if a.get("ate"):
        sql += " AND e.data<=?"; p.append(a["ate"])
    if a.get("status"):
        sql += " AND e.status=?"; p.append(a["status"])
    r = db.rows(sql + " ORDER BY f.nome, e.data", p)
    return {"quantidade": len(r), "total": round(sum(x["valor"] for x in r), 2), "entregas": r}


def gerar_fechamento_fretes(de: str | None = None, ate: str | None = None) -> list[dict]:
    ate = ate or hoje().isoformat()
    de = de or (date.fromisoformat(ate) - timedelta(days=6)).isoformat()
    grupos = db.rows("""SELECT fornecedor_id, count(*) n, sum(valor) total FROM entregas
                        WHERE status='confirmada' AND fechamento_id IS NULL AND data<=? GROUP BY fornecedor_id""", (ate,))
    feitos = []
    for g in grupos:
        f = db.rows("SELECT * FROM fornecedores WHERE id=?", (g["fornecedor_id"],))[0]
        fid = db.execute("INSERT INTO fechamentos_frete (fornecedor_id,de,ate,total) VALUES (?,?,?,?)", (f["id"], de, ate, g["total"]))
        db.execute("UPDATE entregas SET fechamento_id=?, status='fechada' WHERE fornecedor_id=? AND status='confirmada' AND fechamento_id IS NULL AND data<=?",
                   (fid, f["id"], ate))
        feitos.append({"fechamento_id": fid, "freteiro": f["nome"], "entregas": g["n"], "total": g["total"],
                       "texto": texto_fechamento_frete(fid)})
    pend = db.rows("SELECT count(*) n FROM entregas WHERE status='a_confirmar'")[0]["n"]
    if feitos:
        corpo = "\n\n".join(x["texto"] for x in feitos)
        ids = " ".join(str(x["fechamento_id"]) for x in feitos)
        avisar_admins(f"🚚 *Fechamento de fretes da semana*\n\n{corpo}\n\n"
                      + (f"⚠️ Há {pend} entrega(s) informada(s) por freteiro ainda a confirmar.\n" if pend else "")
                      + f"Para mandar aos freteiros e programar o pagamento de sexta, responda *aprovar fretes {ids}* "
                        "(ou diga qual corrigir).")
    return feitos


def texto_fechamento_frete(fechamento_id: int) -> str:
    fe = db.rows("SELECT * FROM fechamentos_frete WHERE id=?", (fechamento_id,))[0]
    f = db.rows("SELECT * FROM fornecedores WHERE id=?", (fe["fornecedor_id"],))[0]
    ent = db.rows("SELECT * FROM entregas WHERE fechamento_id=? ORDER BY data, id", (fechamento_id,))
    linhas = [f"*{f['nome']}* (fechamento #{fechamento_id}) – {date.fromisoformat(fe['de']):%d/%m} a {date.fromisoformat(fe['ate']):%d/%m}"]
    for e in ent:
        linhas.append(f"• {date.fromisoformat(e['data']):%d/%m} – {e['descricao'] or 'entrega'} – {brl(e['valor'])}")
    linhas.append(f"*Total: {len(ent)} entrega(s) – {brl(fe['total'])}*")
    linhas.append(f"Pix: {f['pix'] or '-'}")
    return "\n".join(linhas)


def _gerar_fechamento(a, autor):
    r = gerar_fechamento_fretes(a.get("de"), a.get("ate"))
    return {"ok": True, "fechamentos": [{k: v for k, v in x.items() if k != "texto"} for x in r] or "nenhuma entrega confirmada para fechar"}


def _aprovar_fechamento(a, autor):
    pag = a.get("data_pagamento") or proxima_sexta(hoje()).isoformat()
    ok = []
    for fid in a["fechamento_ids"]:
        fe = db.rows("SELECT * FROM fechamentos_frete WHERE id=? AND status='aguardando_aprovacao'", (fid,))
        if not fe:
            continue
        fe = fe[0]
        f = db.rows("SELECT * FROM fornecedores WHERE id=?", (fe["fornecedor_id"],))[0]
        cid = db.execute("""INSERT INTO contas_pagar (vencimento,empresa,beneficiario,descricao,valor,categoria,status,fornecedor_id,criado_por)
                            VALUES (?,?,?,?,?,'frete','aberta',?,?)""",
                         (pag, f["empresa"] or "?", f["nome"], f"Fretes {fe['de']} a {fe['ate']} (fechamento #{fid}) – Pix {f['pix'] or '-'}",
                          fe["total"], f["id"], autor))
        db.execute("UPDATE fechamentos_frete SET status='enviado', conta_pagar_id=? WHERE id=?", (cid, fid))
        if f["numero"]:
            db.enfileirar(f["numero"], "Olá! Segue o fechamento das suas entregas da semana:\n\n"
                          + texto_fechamento_frete(fid)
                          + f"\n\nPagamento programado para *{date.fromisoformat(pag):%d/%m}* no Pix cadastrado. "
                            "Se tiver alguma divergência, responda por aqui.")
        ok.append({"fechamento_id": fid, "freteiro": f["nome"], "conta_pagar_id": cid})
    return {"ok": True, "aprovados": ok, "pagamento": pag}


EXEC_ADMIN = {
    "listar_cadastros": _listar_cadastros,
    "aprovar_cadastro": _aprovar_cadastro,
    "recusar_cadastro": _recusar_cadastro,
    "cadastrar_fornecedor": _cadastrar_fornecedor,
    "aprovar_alteracao_dados": _aprovar_alteracao,
    "confirmar_cobrancas": _confirmar_cobrancas,
    "registrar_entrega": _registrar_entrega,
    "confirmar_entregas": _confirmar_entregas,
    "listar_entregas": _listar_entregas,
    "gerar_fechamento_fretes": _gerar_fechamento,
    "aprovar_fechamento_frete": _aprovar_fechamento,
}
