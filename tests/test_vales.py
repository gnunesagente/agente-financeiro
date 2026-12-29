"""Teste do fluxo de vale do funcionário (sem internet)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(tmp, "f.db")
os.environ["ALLOWED_NUMBERS"] = "5511993701784:Renan,5511947646496:Grinho"

from app import db, fornecedores as F

db.init()
r = F.EXEC_ADMIN["cadastrar_fornecedor"]({"nome": "Thiago Souza", "numero_whatsapp": "11988887777", "tipo": "funcionario", "pix": "11988887777"}, "Renan")
assert r["ok"]
num = "5511988887777"
r = F.executar_externo("pedir_vale", {"valor": 200, "motivo": "remédio"}, num)
assert r["ok"], r
print("FUNC <-", r["mensagem_para_funcionario"])
pid = r["pedido_id"]
dup = F.executar_externo("pedir_vale", {"valor": 50}, num)
assert not dup["ok"]
fila = db.rows("SELECT para, texto FROM saida_whatsapp")
assert len(fila) == 2 and "Pedido de vale" in fila[0]["texto"]
print("DONO <-", fila[0]["texto"])
r = F.EXEC_ADMIN["aprovar_pedido_vale"]({"pedido_id": pid, "valor": 150}, "Renan"); assert r["ok"], r
F.midia_atual.set((b"\xff\xd8fakejpg", "image/jpeg"))
r = F.EXEC_ADMIN["pagar_pedido_vale"]({"pedido_id": pid}, "Renan"); assert r["ok"], r
print("pago:", r)
ult = db.rows("SELECT para, texto, arquivo, mime FROM saida_whatsapp ORDER BY id DESC LIMIT 2")
assert ult[0]["para"] == num and ult[0]["arquivo"] and os.path.exists(ult[0]["arquivo"])
print("FUNC <-", ult[1]["texto"]); print("FUNC <-", ult[0]["texto"], "+", ult[0]["mime"])
assert db.rows("SELECT valor FROM vales")[0]["valor"] == 150
r = F.executar_externo("pedir_vale", {"valor": 100}, num); assert r["ok"]
r = F.EXEC_ADMIN["recusar_pedido_vale"]({"pedido_id": r["pedido_id"], "motivo": "já tem vale alto esta quinzena"}, "Renan"); assert r["ok"]
print("FUNC <-", db.rows("SELECT texto FROM saida_whatsapp ORDER BY id DESC LIMIT 1")[0]["texto"])
print("OK vales")
