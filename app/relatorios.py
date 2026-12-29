"""Avisos automáticos (vencimentos) e fechamento do mês em PDF."""
import io
import logging
import os
from datetime import date, timedelta

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import agent, config, db, fornecedores, tools, whatsapp

log = logging.getLogger("relatorios")
NOME_EMP = {"RENAN": "Renan Material de Construção", "GNUNES": "G NUNES"}


def _contas(tabela: str, ate: str, incluir_vencidas=True):
    sql = f"SELECT * FROM {tabela} WHERE status='aberta' AND vencimento <= ?"
    return db.rows(sql + " ORDER BY vencimento", (ate,))


def texto_vencimentos(dias: int = 1) -> str | None:
    hoje = tools.hoje()
    ate = (hoje + timedelta(days=dias)).isoformat()
    pagar = _contas("contas_pagar", ate)
    receber = _contas("contas_receber", ate)
    if not pagar and not receber:
        return None
    linhas = ["📅 *Vencimentos*"]

    def rotulo(v):
        d = date.fromisoformat(v)
        if d < hoje:
            return f"⚠️ VENCIDO {d:%d/%m}"
        if d == hoje:
            return f"HOJE {d:%d/%m}"
        if d == hoje + timedelta(days=1):
            return f"AMANHÃ {d:%d/%m}"
        return f"{d:%d/%m}"

    if pagar:
        linhas.append("\n*A pagar:*")
        for c in pagar:
            linhas.append(f"• {rotulo(c['vencimento'])}: {c['beneficiario']} – {tools.brl(c['valor'])} ({c['empresa']})")
        linhas.append(f"Total: {tools.brl(sum(c['valor'] for c in pagar))}")
    if receber:
        linhas.append("\n*A receber de clientes:*")
        for c in receber:
            doc = f" {c['documento']}" if c.get("documento") else ""
            linhas.append(f"• {rotulo(c['vencimento'])}: {c['cliente']}{doc} – {tools.brl(c['valor'])}")
    return "\n".join(linhas)


async def enviar_para_todos(texto: str):
    for numero in config.ALLOWED:
        await whatsapp.enviar_aviso(numero, texto)


async def job_vencimentos_diario():
    t = texto_vencimentos(dias=1)
    if t:
        await enviar_para_todos(t)


def texto_semana() -> str:
    """Fechamento de segunda-feira: semana passada + o que vence na semana + cobranças a confirmar."""
    hoje = tools.hoje()
    ini_ant = hoje - timedelta(days=7)
    fim_ant = hoje - timedelta(days=1)
    r = tools.resumo(ini_ant.isoformat(), fim_ant.isoformat())
    ent = sum(t["total"] for t in r["totais"] if t["tipo"] == "entrada")
    sai = sum(t["total"] for t in r["totais"] if t["tipo"] == "saida")
    linhas = [f"🗓️ *Fechamento da semana* ({ini_ant:%d/%m} a {fim_ant:%d/%m})",
              f"Entrou: {tools.brl(ent)} • Saiu: {tools.brl(sai)} • Resultado: {tools.brl(ent - sai)}"]
    cats = {}
    for x in r["detalhe"]:
        if x["tipo"] == "saida":
            cats[x["categoria"]] = cats.get(x["categoria"], 0) + x["total"]
    for c, v in sorted(cats.items(), key=lambda kv: -kv[1])[:8]:
        linhas.append(f"• {c}: {tools.brl(v)}")
    venc = texto_vencimentos(dias=7)
    linhas.append("\n" + (venc.replace("📅 *Vencimentos*", "📅 *Vence nesta semana*") if venc else "📅 Nada vencendo nesta semana."))
    conf = db.rows("SELECT * FROM contas_pagar WHERE status='a_confirmar' ORDER BY vencimento")
    if conf:
        linhas.append("\n📥 *Cobranças de fornecedores a confirmar:*")
        for c in conf:
            alerta = " ⚠️" if c.get("alerta") else ""
            linhas.append(f"• #{c['id']} {c['beneficiario']} – {tools.brl(c['valor'])} – venc. {date.fromisoformat(c['vencimento']):%d/%m}{alerta}")
        linhas.append("Responda *confirmar* com os números (ex.: confirmar " + " ".join(str(c["id"]) for c in conf[:3]) + ").")
    pend = db.rows("SELECT count(*) n FROM fornecedores WHERE status='pendente'")[0]["n"]
    if pend:
        linhas.append(f"\n🆕 {pend} pedido(s) de cadastro aguardando aprovação.")
    return "\n".join(linhas)


async def job_semana():
    await enviar_para_todos(texto_semana())


async def job_fretes():
    fornecedores.gerar_fechamento_fretes()
    await enviar_fila()


async def enviar_fila():
    for item in db.rows("SELECT * FROM saida_whatsapp WHERE enviado=0 ORDER BY id LIMIT 50"):
        try:
            if item.get("arquivo") and os.path.exists(item["arquivo"]):
                with open(item["arquivo"], "rb") as fh:
                    r = await whatsapp.enviar_midia(item["para"], fh.read(), item.get("mime") or "application/pdf",
                                                    item.get("nome_arquivo") or "comprovante", item["texto"])
                if getattr(r, "status_code", 200) >= 400:  # fora da janela de 24h: manda o aviso em texto
                    log.warning("mídia não foi (%s): %s", r.status_code, r.text[:300])
                    await whatsapp.enviar_aviso(item["para"], item["texto"] + "\n(o comprovante está com o financeiro)")
            else:
                await whatsapp.enviar_aviso(item["para"], item["texto"])
            db.execute("UPDATE saida_whatsapp SET enviado=1 WHERE id=?", (item["id"],))
        except Exception:
            log.exception("falha ao enviar item %s da fila", item["id"])


# ---------------------------------------------------------------- fechamento
def dados_mes(ano: int, mes: int) -> dict:
    ini = date(ano, mes, 1)
    fim = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    prox_fim = (fim + timedelta(days=1)).replace(day=28) + timedelta(days=4)
    prox_fim = prox_fim.replace(day=1) - timedelta(days=1)
    return {
        "periodo": {"de": ini.isoformat(), "ate": fim.isoformat()},
        "resumo": tools.resumo(ini.isoformat(), fim.isoformat()),
        "vales_abertos": tools._consultar_vales({}, "sistema"),
        "a_pagar_proximo_mes": db.rows("SELECT * FROM contas_pagar WHERE status='aberta' AND vencimento<=? ORDER BY vencimento", (prox_fim.isoformat(),)),
        "a_receber_proximo_mes": db.rows("SELECT * FROM contas_receber WHERE status='aberta' AND vencimento<=? ORDER BY vencimento", (prox_fim.isoformat(),)),
        "formas_pagamento_saida": db.rows(
            "SELECT coalesce(forma_pagamento,'?') forma, sum(valor) total FROM lancamentos WHERE excluido=0 AND tipo='saida' AND data BETWEEN ? AND ? GROUP BY forma ORDER BY total DESC",
            (ini.isoformat(), fim.isoformat())),
    }


def pdf_fechamento(d: dict) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6*cm, rightMargin=1.6*cm, topMargin=1.4*cm, bottomMargin=1.4*cm)
    AZ = colors.HexColor("#1F3A5F")
    h1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=16, textColor=AZ, leading=20, spaceAfter=6)
    h2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=11.5, textColor=AZ, spaceBefore=10, spaceAfter=4)
    p = ParagraphStyle("p", fontName="Helvetica", fontSize=9.5, leading=12)

    def tabela(cab, linhas, larg):
        t = Table([cab] + linhas, colWidths=larg, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), AZ), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B8C4D3")),
            ("ALIGN", (-1, 1), (-1, -1), "RIGHT"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F5F9")]),
        ]))
        return t

    per = d["periodo"]
    el = [Paragraph(f"Fechamento financeiro – {date.fromisoformat(per['de']):%m/%Y}", h1),
          Paragraph(f"Período: {date.fromisoformat(per['de']):%d/%m/%Y} a {date.fromisoformat(per['ate']):%d/%m/%Y}", p)]

    tot = {(t["empresa"], t["tipo"]): t["total"] for t in d["resumo"]["totais"]}
    linhas = []
    for e in ("RENAN", "GNUNES"):
        ent, sai = tot.get((e, "entrada"), 0), tot.get((e, "saida"), 0)
        linhas.append([NOME_EMP[e], tools.brl(ent), tools.brl(sai), tools.brl(ent - sai)])
    te = sum(v for (e, t), v in tot.items() if t == "entrada"); ts = sum(v for (e, t), v in tot.items() if t == "saida")
    linhas.append(["TOTAL", tools.brl(te), tools.brl(ts), tools.brl(te - ts)])
    el += [Paragraph("Resultado", h2), tabela(["Empresa", "Entrou", "Saiu", "Resultado"], linhas, [6*cm, 3.6*cm, 3.6*cm, 3.6*cm])]

    saidas = [x for x in d["resumo"]["detalhe"] if x["tipo"] == "saida"]
    el += [Paragraph("Para onde foi o dinheiro (saídas)", h2),
           tabela(["Empresa", "Categoria", "Detalhe", "Qtd", "Total"],
                  [[x["empresa"], x["categoria"], x["sub"] or "-", str(x["n"]), tools.brl(x["total"])] for x in saidas] or [["-", "-", "-", "-", "-"]],
                  [2.4*cm, 3.8*cm, 5.2*cm, 1.4*cm, 3.4*cm])]

    vales = d["vales_abertos"]["por_funcionario"]
    if vales:
        el += [Paragraph("Vales abertos (a descontar)", h2),
               tabela(["Funcionário", "Total"], [[k, tools.brl(v)] for k, v in vales.items()], [10*cm, 4*cm])]

    for titulo, chave, nome in (("Contas a pagar (até o fim do próximo mês)", "a_pagar_proximo_mes", "beneficiario"),
                                ("A receber de clientes (até o fim do próximo mês)", "a_receber_proximo_mes", "cliente")):
        r = d[chave]
        el += [Paragraph(titulo, h2),
               tabela(["Vencimento", "Empresa", "Nome", "Valor"],
                      [[date.fromisoformat(c["vencimento"]).strftime("%d/%m/%Y"), c["empresa"], c[nome], tools.brl(c["valor"])] for c in r] or [["-", "-", "nada cadastrado", "-"]],
                      [2.8*cm, 2.4*cm, 8*cm, 3.2*cm])]
    el.append(Spacer(1, 8))
    doc.build(el)
    return buf.getvalue()


async def enviar_fechamento(ano: int, mes: int, para: list[str] | None = None):
    d = dados_mes(ano, mes)
    texto = agent.gerar_texto(
        "Faça o FECHAMENTO DO MÊS para o WhatsApp (curto, no máximo ~40 linhas), seguindo a seção 9 do seu prompt: "
        "entrou, saiu por categoria (maior para menor), resultado por empresa e total, pago à vista x a receber, "
        "contas do próximo mês e alertas. Use só os números dos dados.", d)
    pdf = pdf_fechamento(d)
    nome = f"Fechamento_{ano}-{mes:02d}.pdf"
    for numero in (para or list(config.ALLOWED)):
        await whatsapp.enviar_aviso(numero, texto)
        await whatsapp.enviar_documento(numero, pdf, nome, f"Fechamento {mes:02d}/{ano}")


async def job_fechamento():
    hoje = tools.hoje()
    amanha = hoje + timedelta(days=1)
    if amanha.day == 1:  # roda no último dia do mês
        await enviar_fechamento(hoje.year, hoje.month)
