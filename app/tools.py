"""Ferramentas que o Claude usa para gravar e consultar o financeiro."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, db

EMPRESAS = ["RENAN", "GNUNES"]
CATEGORIAS_SAIDA = [
    "material", "frete", "diesel", "manutencao", "pedagio", "documentos_veiculo",
    "folha", "alimentacao", "ferramentas_epi", "administrativo", "marketing",
    "parcelas_financiamento", "impostos", "outros",
]
CATEGORIAS_ENTRADA = ["venda", "outros_recebimentos"]


def agora() -> datetime:
    return datetime.now(ZoneInfo(config.TZ))


def hoje() -> date:
    return agora().date()


def proximo_pagamento(d: date) -> str:
    """Vales são descontados no dia 15 ou 30 (no fim do mês, se o mês for curto)."""
    if d.day <= 15:
        return d.replace(day=15).isoformat()
    fim = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return min(fim, d.replace(day=min(30, fim.day))).isoformat()


def brl(v: float) -> str:
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


# ----------------------------------------------------------------------------
# Definição das ferramentas (formato da API da Anthropic)
# ----------------------------------------------------------------------------
TOOLS = [
    {
        "name": "registrar_lancamento",
        "description": "Grava uma saída (despesa/pagamento) ou entrada (recebimento). Use depois de ler a nota, cupom, comprovante ou mensagem. Antes, use buscar_lancamentos se houver chance de ser duplicado.",
        "input_schema": {
            "type": "object",
            "properties": {
                "data": {"type": "string", "description": "AAAA-MM-DD do gasto/recebimento"},
                "tipo": {"type": "string", "enum": ["saida", "entrada"]},
                "empresa": {"type": "string", "enum": EMPRESAS},
                "categoria": {"type": "string", "enum": CATEGORIAS_SAIDA + CATEGORIAS_ENTRADA},
                "subcategoria": {"type": "string", "description": "veículo (caminhao_azul, agrale, hr, hd80, maquina, empilhadeira), funcionário, tipo de material etc."},
                "descricao": {"type": "string"},
                "fornecedor": {"type": "string", "description": "fornecedor / beneficiário / cliente"},
                "valor": {"type": "number"},
                "forma_pagamento": {"type": "string", "description": "pix, dinheiro, debito, credito, boleto, cheque, transferencia"},
                "documento": {"type": "string", "description": "nº da NF/cupom/ID do Pix"},
                "observacao": {"type": "string"},
            },
            "required": ["data", "tipo", "empresa", "categoria", "descricao", "valor"],
        },
    },
    {
        "name": "registrar_vale",
        "description": "Grava um vale (adiantamento de salário) de um funcionário. NÃO registre como lançamento de despesa. Retorna o total de vales abertos do funcionário.",
        "input_schema": {
            "type": "object",
            "properties": {
                "data": {"type": "string"},
                "funcionario": {"type": "string"},
                "valor": {"type": "number"},
                "observacao": {"type": "string"},
            },
            "required": ["data", "funcionario", "valor"],
        },
    },
    {
        "name": "marcar_vales_descontados",
        "description": "Marca como descontados os vales abertos de um funcionário (quando o pagamento do dia 15/30 foi feito).",
        "input_schema": {
            "type": "object",
            "properties": {"funcionario": {"type": "string"}, "ate_data": {"type": "string", "description": "descontar vales até esta data (inclusive)"}},
            "required": ["funcionario"],
        },
    },
    {
        "name": "registrar_conta_pagar",
        "description": "Grava um boleto/fatura/parcela que ainda vai vencer.",
        "input_schema": {
            "type": "object",
            "properties": {
                "vencimento": {"type": "string"},
                "empresa": {"type": "string", "enum": EMPRESAS},
                "beneficiario": {"type": "string"},
                "descricao": {"type": "string"},
                "valor": {"type": "number"},
                "categoria": {"type": "string", "enum": CATEGORIAS_SAIDA},
                "codigo_barras": {"type": "string"},
            },
            "required": ["vencimento", "empresa", "beneficiario", "valor"],
        },
    },
    {
        "name": "dar_baixa_conta_pagar",
        "description": "Marca uma conta a pagar como paga (quando chega o comprovante). Também cria o lançamento de saída correspondente.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta_id": {"type": "integer"},
                "data_pagamento": {"type": "string"},
                "forma_pagamento": {"type": "string"},
            },
            "required": ["conta_id", "data_pagamento"],
        },
    },
    {
        "name": "registrar_conta_receber",
        "description": "Grava um valor que um cliente vai pagar (boleto emitido, venda a prazo).",
        "input_schema": {
            "type": "object",
            "properties": {
                "vencimento": {"type": "string"},
                "empresa": {"type": "string", "enum": EMPRESAS},
                "cliente": {"type": "string"},
                "documento": {"type": "string"},
                "valor": {"type": "number"},
            },
            "required": ["vencimento", "empresa", "cliente", "valor"],
        },
    },
    {
        "name": "dar_baixa_conta_receber",
        "description": "Marca um recebível como recebido e cria o lançamento de entrada.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta_id": {"type": "integer"},
                "data_recebimento": {"type": "string"},
                "forma_pagamento": {"type": "string"},
            },
            "required": ["conta_id", "data_recebimento"],
        },
    },
    {
        "name": "buscar_lancamentos",
        "description": "Procura lançamentos por período, texto, valor, categoria ou empresa. Use para checar duplicidade e responder perguntas.",
        "input_schema": {
            "type": "object",
            "properties": {
                "de": {"type": "string"}, "ate": {"type": "string"},
                "texto": {"type": "string", "description": "busca em descrição/fornecedor/documento"},
                "valor": {"type": "number"},
                "categoria": {"type": "string"}, "subcategoria": {"type": "string"},
                "empresa": {"type": "string"}, "tipo": {"type": "string"},
                "limite": {"type": "integer"},
            },
        },
    },
    {
        "name": "listar_contas",
        "description": "Lista contas a pagar ou a receber abertas (opcionalmente até uma data).",
        "input_schema": {
            "type": "object",
            "properties": {
                "tipo": {"type": "string", "enum": ["pagar", "receber"]},
                "ate": {"type": "string"},
                "incluir_vencidas": {"type": "boolean"},
            },
            "required": ["tipo"],
        },
    },
    {
        "name": "consultar_vales",
        "description": "Mostra os vales abertos (ainda não descontados), por funcionário.",
        "input_schema": {"type": "object", "properties": {"funcionario": {"type": "string"}}},
    },
    {
        "name": "resumo_periodo",
        "description": "Totais de entradas e saídas por categoria/subcategoria num período, por empresa.",
        "input_schema": {
            "type": "object",
            "properties": {"de": {"type": "string"}, "ate": {"type": "string"}, "empresa": {"type": "string"}},
            "required": ["de", "ate"],
        },
    },
    {
        "name": "corrigir_lancamento",
        "description": "Altera campos de um lançamento já gravado (só quando pedirem correção).",
        "input_schema": {
            "type": "object",
            "properties": {
                "lancamento_id": {"type": "integer"},
                "campos": {"type": "object", "description": "campos a alterar, ex.: {\"valor\": 100, \"categoria\": \"frete\"}"},
            },
            "required": ["lancamento_id", "campos"],
        },
    },
    {
        "name": "excluir_lancamento",
        "description": "Exclui um lançamento. Só use se o Renan pedir explicitamente.",
        "input_schema": {
            "type": "object",
            "properties": {"lancamento_id": {"type": "integer"}, "motivo": {"type": "string"}},
            "required": ["lancamento_id", "motivo"],
        },
    },
]


# ----------------------------------------------------------------------------
# Execução
# ----------------------------------------------------------------------------
def _registrar_lancamento(a, autor):
    lid = db.execute(
        """INSERT INTO lancamentos (data,tipo,empresa,categoria,subcategoria,descricao,fornecedor,
           valor,forma_pagamento,documento,observacao,criado_por) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (a["data"], a["tipo"], a["empresa"], a["categoria"], a.get("subcategoria"), a["descricao"],
         a.get("fornecedor"), float(a["valor"]), a.get("forma_pagamento"), a.get("documento"),
         a.get("observacao"), autor),
    )
    return {"ok": True, "lancamento_id": lid}


def _registrar_vale(a, autor):
    d = date.fromisoformat(a["data"])
    descontar = proximo_pagamento(d)
    vid = db.execute(
        "INSERT INTO vales (data,funcionario,valor,descontar_em,observacao,criado_por) VALUES (?,?,?,?,?,?)",
        (a["data"], a["funcionario"].strip().title(), float(a["valor"]), descontar, a.get("observacao"), autor),
    )
    abertos = db.rows(
        "SELECT data, valor FROM vales WHERE lower(funcionario)=lower(?) AND descontado=0 ORDER BY data",
        (a["funcionario"].strip(),),
    )
    return {"ok": True, "vale_id": vid, "descontar_em": descontar,
            "vales_abertos": abertos, "total_aberto": round(sum(v["valor"] for v in abertos), 2)}


def _descontar_vales(a, autor):
    ate = a.get("ate_data") or hoje().isoformat()
    abertos = db.rows("SELECT id, valor FROM vales WHERE lower(funcionario)=lower(?) AND descontado=0 AND data<=?",
                      (a["funcionario"].strip(), ate))
    for v in abertos:
        db.execute("UPDATE vales SET descontado=1 WHERE id=?", (v["id"],))
    return {"ok": True, "vales_descontados": len(abertos), "total": round(sum(v["valor"] for v in abertos), 2)}


def _registrar_conta_pagar(a, autor):
    cid = db.execute(
        """INSERT INTO contas_pagar (vencimento,empresa,beneficiario,descricao,valor,categoria,codigo_barras,criado_por)
           VALUES (?,?,?,?,?,?,?,?)""",
        (a["vencimento"], a["empresa"], a["beneficiario"], a.get("descricao"), float(a["valor"]),
         a.get("categoria"), a.get("codigo_barras"), autor),
    )
    return {"ok": True, "conta_id": cid}


def _baixa_pagar(a, autor):
    c = db.rows("SELECT * FROM contas_pagar WHERE id=?", (a["conta_id"],))
    if not c:
        return {"ok": False, "erro": "conta não encontrada"}
    c = c[0]
    lid = _registrar_lancamento({
        "data": a["data_pagamento"], "tipo": "saida", "empresa": c["empresa"],
        "categoria": c["categoria"] or "outros", "descricao": c["descricao"] or f"Boleto {c['beneficiario']}",
        "fornecedor": c["beneficiario"], "valor": c["valor"], "forma_pagamento": a.get("forma_pagamento", "boleto"),
        "observacao": f"baixa da conta a pagar #{c['id']} (venc. {c['vencimento']})",
    }, autor)["lancamento_id"]
    db.execute("UPDATE contas_pagar SET status='paga', pago_em=?, lancamento_id=? WHERE id=?",
               (a["data_pagamento"], lid, c["id"]))
    return {"ok": True, "lancamento_id": lid}


def _registrar_conta_receber(a, autor):
    cid = db.execute(
        "INSERT INTO contas_receber (vencimento,empresa,cliente,documento,valor) VALUES (?,?,?,?,?)",
        (a["vencimento"], a["empresa"], a["cliente"], a.get("documento"), float(a["valor"])),
    )
    return {"ok": True, "conta_id": cid}


def _baixa_receber(a, autor):
    c = db.rows("SELECT * FROM contas_receber WHERE id=?", (a["conta_id"],))
    if not c:
        return {"ok": False, "erro": "recebível não encontrado"}
    c = c[0]
    lid = _registrar_lancamento({
        "data": a["data_recebimento"], "tipo": "entrada", "empresa": c["empresa"], "categoria": "venda",
        "descricao": f"Recebimento {c['documento'] or ''} {c['cliente']}".strip(), "fornecedor": c["cliente"],
        "valor": c["valor"], "forma_pagamento": a.get("forma_pagamento"), "documento": c["documento"],
    }, autor)["lancamento_id"]
    db.execute("UPDATE contas_receber SET status='recebida', recebido_em=? WHERE id=?",
               (a["data_recebimento"], c["id"]))
    return {"ok": True, "lancamento_id": lid}


def _buscar(a, autor):
    sql, p = "SELECT * FROM lancamentos WHERE excluido=0", []
    for campo, op in (("de", ">="), ("ate", "<=")):
        if a.get(campo):
            sql += f" AND data {op} ?"; p.append(a[campo])
    for campo in ("categoria", "subcategoria", "empresa", "tipo"):
        if a.get(campo):
            sql += f" AND lower({campo}) = lower(?)"; p.append(a[campo])
    if a.get("valor") is not None:
        sql += " AND abs(valor - ?) < 0.01"; p.append(float(a["valor"]))
    if a.get("texto"):
        sql += " AND (descricao LIKE ? OR fornecedor LIKE ? OR documento LIKE ? OR observacao LIKE ?)"
        p += [f"%{a['texto']}%"] * 4
    sql += " ORDER BY data DESC, id DESC LIMIT ?"; p.append(int(a.get("limite") or 30))
    r = db.rows(sql, p)
    return {"quantidade": len(r), "total": round(sum(x["valor"] for x in r), 2), "lancamentos": r}


def _listar_contas(a, autor):
    tabela = "contas_pagar" if a["tipo"] == "pagar" else "contas_receber"
    sql, p = f"SELECT * FROM {tabela} WHERE status='aberta'", []
    if a.get("ate"):
        sql += " AND vencimento <= ?"; p.append(a["ate"])
    if a.get("incluir_vencidas") is False:
        sql += " AND vencimento >= ?"; p.append(hoje().isoformat())
    r = db.rows(sql + " ORDER BY vencimento", p)
    return {"quantidade": len(r), "total": round(sum(x["valor"] for x in r), 2), "contas": r}


def _consultar_vales(a, autor):
    sql, p = "SELECT funcionario, data, valor, descontar_em FROM vales WHERE descontado=0", []
    if a.get("funcionario"):
        sql += " AND lower(funcionario)=lower(?)"; p.append(a["funcionario"].strip())
    r = db.rows(sql + " ORDER BY funcionario, data", p)
    tot = {}
    for v in r:
        tot[v["funcionario"]] = round(tot.get(v["funcionario"], 0) + v["valor"], 2)
    return {"por_funcionario": tot, "vales": r}


def resumo(de: str, ate: str, empresa: str | None = None) -> dict:
    sql = ("SELECT empresa, tipo, categoria, coalesce(subcategoria,'') sub, sum(valor) total, count(*) n "
           "FROM lancamentos WHERE excluido=0 AND data BETWEEN ? AND ?")
    p = [de, ate]
    if empresa:
        sql += " AND empresa=?"; p.append(empresa)
    r = db.rows(sql + " GROUP BY empresa, tipo, categoria, sub ORDER BY total DESC", p)
    tot = {}
    for x in r:
        k = (x["empresa"], x["tipo"])
        tot[k] = tot.get(k, 0) + x["total"]
    totais = [{"empresa": k[0], "tipo": k[1], "total": round(v, 2)} for k, v in tot.items()]
    return {"de": de, "ate": ate, "totais": totais, "detalhe": r}


def _resumo(a, autor):
    return resumo(a["de"], a["ate"], a.get("empresa"))


PERMITIDOS = {"data", "tipo", "empresa", "categoria", "subcategoria", "descricao", "fornecedor",
              "valor", "forma_pagamento", "documento", "observacao"}


def _corrigir(a, autor):
    campos = {k: v for k, v in (a.get("campos") or {}).items() if k in PERMITIDOS}
    if not campos:
        return {"ok": False, "erro": "nenhum campo válido"}
    sets = ", ".join(f"{k}=?" for k in campos)
    db.execute(f"UPDATE lancamentos SET {sets} WHERE id=?", (*campos.values(), a["lancamento_id"]))
    return {"ok": True, "alterado": campos}


def _excluir(a, autor):
    db.execute("UPDATE lancamentos SET excluido=1, observacao=coalesce(observacao,'')||? WHERE id=?",
               (f" [excluído por {autor}: {a['motivo']}]", a["lancamento_id"]))
    return {"ok": True}


EXECUTORES = {
    "registrar_lancamento": _registrar_lancamento,
    "registrar_vale": _registrar_vale,
    "marcar_vales_descontados": _descontar_vales,
    "registrar_conta_pagar": _registrar_conta_pagar,
    "dar_baixa_conta_pagar": _baixa_pagar,
    "registrar_conta_receber": _registrar_conta_receber,
    "dar_baixa_conta_receber": _baixa_receber,
    "buscar_lancamentos": _buscar,
    "listar_contas": _listar_contas,
    "consultar_vales": _consultar_vales,
    "resumo_periodo": _resumo,
    "corrigir_lancamento": _corrigir,
    "excluir_lancamento": _excluir,
}


def executar(nome: str, args: dict, autor: str) -> dict:
    fn = EXECUTORES.get(nome)
    if not fn:
        return {"ok": False, "erro": f"ferramenta desconhecida: {nome}"}
    try:
        return fn(args or {}, autor)
    except Exception as e:  # devolve o erro para o Claude corrigir
        return {"ok": False, "erro": str(e)}
