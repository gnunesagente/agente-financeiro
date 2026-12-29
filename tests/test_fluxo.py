"""Teste ponta a ponta sem internet: simula o webhook da Meta e as respostas do Claude."""
import os
import sys
import tempfile
from datetime import timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["ALLOWED_NUMBERS"] = "5511900000001:Renan,5511900000002:Grinho"
os.environ["WA_VERIFY_TOKEN"] = "segredo"

from fastapi.testclient import TestClient  # noqa: E402

from app import agent, db, main, relatorios, tools, whatsapp  # noqa: E402

enviados = []


async def fake_enviar_texto(para, texto):
    enviados.append((para, texto))


async def fake_aviso(para, texto):
    enviados.append((para, "AVISO:" + texto))


async def fake_doc(para, conteudo, nome, legenda="", mime="application/pdf"):
    enviados.append((para, f"DOC:{nome}:{len(conteudo)}"))


async def nada(*a, **k):
    return None


whatsapp.enviar_texto = fake_enviar_texto
whatsapp.enviar_aviso = fake_aviso
whatsapp.enviar_documento = fake_doc
whatsapp.marcar_lida = nada


def bloco_tool(nome, args, i):
    return SimpleNamespace(type="tool_use", id=f"t{i}", name=nome, input=args,
                           model_dump=lambda: {"type": "tool_use", "id": f"t{i}", "name": nome, "input": args})


def bloco_texto(t):
    return SimpleNamespace(type="text", text=t, model_dump=lambda: {"type": "text", "text": t})


class FakeClaude:
    """Responde com um roteiro: 1ª chamada usa ferramentas, 2ª dá o texto final."""
    def __init__(self, roteiro):
        self.roteiro = list(roteiro)
        self.messages = self

    def create(self, **kw):
        pass
        passo = self.roteiro.pop(0)
        return SimpleNamespace(stop_reason=passo[0], content=passo[1])


def webhook(numero, texto, mid):
    return {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": numero, "profile": {"name": "x"}}],
        "messages": [{"from": numero, "id": mid, "type": "text", "text": {"body": texto}}]}}]}]}


def test_fluxo_completo():
    with TestClient(main.app) as c:
        # verificação do webhook
        r = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "segredo", "hub.challenge": "42"})
        assert r.text == "42"
        assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "errado"}).status_code == 403

        hoje = tools.hoje().isoformat()
        # 1) Renan manda "vale mineiro 400"
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("registrar_vale", {"data": hoje, "funcionario": "Mineiro", "valor": 400}, 1)]),
            ("end_turn", [bloco_texto("✅ Vale Mineiro R$ 400 lançado.")]),
        ])
        c.post("/webhook", json=webhook("5511900000001", "vale mineiro 400", "m1"))
        assert enviados[-1] == ("5511900000001", "✅ Vale Mineiro R$ 400 lançado.")
        assert db.rows("SELECT * FROM vales")[0]["funcionario"] == "Mineiro"

        # webhook repetido não processa de novo
        n = len(enviados)
        c.post("/webhook", json=webhook("5511900000001", "vale mineiro 400", "m1"))
        assert len(enviados) == n

        # número desconhecido cai no atendimento de cadastro (sem ferramentas de admin)
        agent._client = FakeClaude([("end_turn", [bloco_texto("Para cadastro, envie nome, CPF/CNPJ e Pix.")])])
        c.post("/webhook", json=webhook("5511999999999", "oi", "m2"))
        assert enviados[-1][0] == "5511999999999" and len(enviados) == n + 1
        assert db.rows("SELECT count(*) n FROM lancamentos")[0]["n"] == 0

        # 2) Grinho manda diesel + boleto a pagar amanhã
        amanha = (tools.hoje() + timedelta(days=1)).isoformat()
        agent._client = FakeClaude([
            ("tool_use", [
                bloco_tool("registrar_lancamento", {"data": hoje, "tipo": "saida", "empresa": "GNUNES", "categoria": "diesel",
                                                    "subcategoria": "caminhao_azul", "descricao": "Diesel S500 125,37 L",
                                                    "fornecedor": "Active Auto Posto", "valor": 826.18, "forma_pagamento": "credito"}, 2),
                bloco_tool("registrar_conta_pagar", {"vencimento": amanha, "empresa": "GNUNES", "beneficiario": "Serasa",
                                                     "valor": 297.06, "categoria": "administrativo"}, 3),
            ]),
            ("end_turn", [bloco_texto("✅ Diesel azul R$ 826,18 e boleto Serasa cadastrado.")]),
        ])
        c.post("/webhook", json=webhook("5511900000002", "diesel azul e boleto serasa", "m3"))
        assert "Serasa" in enviados[-1][1]

        # 3) aviso diário de vencimentos
        import asyncio
        asyncio.run(relatorios.job_vencimentos_diario())
        avisos = [t for p, t in enviados if t.startswith("AVISO:")]
        assert len(avisos) == 2 and "AMANHÃ" in avisos[-1] and "Serasa" in avisos[-1]

        # 4) resumo e PDF do mês
        d = relatorios.dados_mes(tools.hoje().year, tools.hoje().month)
        assert any(x["categoria"] == "diesel" for x in d["resumo"]["detalhe"])
        assert d["vales_abertos"]["por_funcionario"]["Mineiro"] == 400
        pdf = relatorios.pdf_fechamento(d)
        assert pdf[:4] == b"%PDF"
        with open("/home/claude/teste_fechamento.pdf", "wb") as f:
            f.write(pdf)

        # 5) comando "fechamento"
        agent._client = FakeClaude([("end_turn", [bloco_texto("Fechamento: saiu R$ 826,18.")])])
        c.post("/webhook", json=webhook("5511900000001", "fechamento", "m4"))
        assert any(t.startswith("DOC:Fechamento_") for p, t in enviados)


if __name__ == "__main__":
    test_fluxo_completo()
    print("OK -", len(enviados), "mensagens simuladas")
    for p, t in enviados:
        print(p, "|", t[:120].replace("\n", " / "))
