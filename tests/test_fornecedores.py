"""Teste: cadastro com aprovação, cobrança de fornecedor, alerta de boleto, fechamento de fretes."""
import asyncio, os, sys, tempfile
from datetime import timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "f.db")
os.environ["ALLOWED_NUMBERS"] = "5511900000001:Renan,5511900000002:Grinho"
from fastapi.testclient import TestClient
from app import agent, db, fornecedores, main, relatorios, tools, whatsapp
from tests.test_fluxo import FakeClaude, bloco_texto, bloco_tool, webhook, enviados, fake_aviso, fake_enviar_texto

whatsapp.enviar_texto = fake_enviar_texto; whatsapp.enviar_aviso = fake_aviso
async def nada(*a, **k): return None
whatsapp.marcar_lida = nada

FRETEIRO = "5511977776666"; RENAN = "5511900000001"


def para(n):
    return [t for p, t in enviados if p == n]


def test_fornecedores():
    with TestClient(main.app) as c:
        hoje = tools.hoje()
        # 1) desconhecido manda boleto → só pede cadastro; manda dados → solicitar_cadastro
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("solicitar_cadastro", {"nome": "Fernando Luis", "documento": "123.456.789-00",
                                                           "pix": "12345678900", "banco": "Bradesco", "tipo": "freteiro"}, 1)]),
            ("end_turn", [bloco_texto("Obrigado! Seu cadastro foi enviado para aprovação.")]),
        ])
        c.post("/webhook", json=webhook(FRETEIRO, "Fernando, CPF 123.456.789-00, pix 12345678900", "x1"))
        assert para(FRETEIRO)[-1].startswith("Obrigado")
        assert any("Pedido de cadastro #1" in t for t in para(RENAN)), "admins avisados"
        assert fornecedores.por_numero(FRETEIRO)["status"] == "pendente"

        # 2) Renan aprova
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("aprovar_cadastro", {"cadastro_id": 1, "empresa": "GNUNES"}, 2)]),
            ("end_turn", [bloco_texto("✅ Fernando aprovado.")]),
        ])
        c.post("/webhook", json=webhook(RENAN, "aprovar 1", "x2"))
        assert fornecedores.por_numero(FRETEIRO)["status"] == "aprovado"
        assert any("Cadastro aprovado" in t for t in para(FRETEIRO))

        # 3) fornecedor aprovado manda boleto com CNPJ diferente → a confirmar + alerta
        venc = (hoje + timedelta(days=3)).isoformat()
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("registrar_cobranca", {"vencimento": venc, "valor": 950.0, "descricao": "Boleto fretes",
                                                           "beneficiario_documento": "99.999.999/0001-99", "empresa": "GNUNES"}, 3)]),
            ("end_turn", [bloco_texto("Recebido, obrigado!")]),
        ])
        c.post("/webhook", json=webhook(FRETEIRO, "segue boleto", "x3"))
        cp = db.rows("SELECT * FROM contas_pagar")[0]
        assert cp["status"] == "a_confirmar" and cp["alerta"]
        assert any("possível boleto falso" in t for t in para(RENAN))

        # 4) Renan registra entregas e gera/aprova fechamento
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("registrar_entrega", {"freteiro": "fernando", "data": hoje.isoformat(), "valor": 200,
                                                          "quantidade": 3, "descricao": "areia Vila Madalena"}, 4)]),
            ("end_turn", [bloco_texto("✅ 3 entregas do Fernando.")]),
        ])
        c.post("/webhook", json=webhook(RENAN, "fernando 3 entregas 200", "x4"))
        asyncio.run(relatorios.job_fretes())
        msg = [t for t in para(RENAN) if "Fechamento de fretes" in t][-1]
        assert "R$ 600,00" in msg and "aprovar fretes 1" in msg
        agent._client = FakeClaude([
            ("tool_use", [bloco_tool("aprovar_fechamento_frete", {"fechamento_ids": [1]}, 5)]),
            ("end_turn", [bloco_texto("✅ Enviado ao Fernando, pagamento sexta.")]),
        ])
        c.post("/webhook", json=webhook(RENAN, "aprovar fretes 1", "x5"))
        assert any("fechamento das suas entregas" in t and "R$ 600,00" in t for t in para(FRETEIRO))
        conta = db.rows("SELECT * FROM contas_pagar WHERE categoria='frete' AND status='aberta'")[0]
        assert conta["valor"] == 600 and tools.date.fromisoformat(conta["vencimento"]).weekday() == 4

        # 5) segunda-feira
        txt = relatorios.texto_semana()
        assert "a confirmar" in txt and "#1" in txt
        print(txt)


if __name__ == "__main__":
    test_fornecedores()
    print("\nOK fornecedores")
