"""Servidor do Agente Financeiro: recebe o webhook do WhatsApp e agenda os avisos."""
import asyncio
import logging
import re
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import agent, config, db, fornecedores, relatorios, tools, whatsapp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("main")
agenda = AsyncIOScheduler(timezone=config.TZ)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    h = config.HORA_AVISO
    agenda.add_job(relatorios.job_vencimentos_diario, "cron", hour=h, minute=0, id="vencimentos")
    agenda.add_job(relatorios.job_semana, "cron", day_of_week="mon", hour=h, minute=5, id="semana")
    agenda.add_job(relatorios.job_fechamento, "cron", hour=18, minute=0, id="fechamento")
    agenda.add_job(relatorios.job_fretes, "cron", day_of_week="thu", hour=17, minute=0, id="fretes")
    agenda.add_job(relatorios.enviar_fila, "interval", minutes=1, id="fila")
    agenda.start()
    log.info("Agente Financeiro iniciado. Números autorizados: %s", list(config.ALLOWED.values()))
    asyncio.create_task(conferir_whatsapp())
    yield
    agenda.shutdown()


async def conferir_whatsapp():
    """Na partida: assina a conta do WhatsApp no app (para o webhook receber) e mostra o status do número."""
    import httpx
    if not config.WA_TOKEN:
        log.warning("WA_TOKEN vazio: não dá para conferir o WhatsApp")
        return
    base = f"https://graph.facebook.com/{config.WA_API_VERSION}"
    cab = {"Authorization": f"Bearer {config.WA_TOKEN}"}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            if config.WA_WABA_ID:
                r = await c.post(f"{base}/{config.WA_WABA_ID}/subscribed_apps", headers=cab)
                log.info("Assinatura da conta WhatsApp no app: %s %s", r.status_code, r.text[:300])
            r = await c.get(f"{base}/{config.WA_PHONE_NUMBER_ID}", headers=cab,
                            params={"fields": "display_phone_number,verified_name,status,code_verification_status,quality_rating,platform_type,name_status"})
            log.info("Status do número: %s %s", r.status_code, r.text[:400])
    except Exception as e:  # nunca derruba o servidor
        log.warning("Falha ao conferir o WhatsApp: %s", e)
    log.info("Modelo do Claude em uso: %s", await asyncio.to_thread(agent.modelo))
    if not config.OPENAI_API_KEY:
        try:
            await asyncio.to_thread(agent._whisper_local)  # baixa/carrega o modelo de áudio já na partida
        except Exception as e:
            log.warning("Whisper local não carregou: %s", e)


app = FastAPI(title="Agente Financeiro", lifespan=lifespan)
_locks: dict[str, asyncio.Lock] = {}


@app.get("/")
def saude():
    return {"ok": True, "servico": "agente-financeiro"}


PAGINA_PRIVACIDADE = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Política de Privacidade – Agente Financeiro</title>
<style>body{font-family:Arial,sans-serif;max-width:760px;margin:40px auto;padding:0 16px;line-height:1.55;color:#222}h1{font-size:24px}h2{font-size:18px;margin-top:28px}</style></head><body>
<h1>Política de Privacidade – Agente Financeiro (Grupo MN)</h1>
<p>Última atualização: 29/12/2026.</p>
<p>O Agente Financeiro é um assistente de uso interno do Grupo MN (R H Marchesini Neves Materiais de Construção e G NUNES Areia Pedra &amp; Transportes), que funciona pelo WhatsApp Business. Ele registra contas a pagar e a receber, notas, boletos e comprovantes enviados pelos responsáveis da empresa e por fornecedores cadastrados.</p>
<h2>Quais dados coletamos</h2>
<p>Número de telefone e nome de perfil do WhatsApp de quem envia mensagens; o conteúdo das mensagens, imagens, documentos e áudios enviados; e, no caso de fornecedores e freteiros, os dados de cadastro informados (nome, CPF ou CNPJ, banco e chave Pix).</p>
<h2>Para que usamos</h2>
<p>Exclusivamente para o controle financeiro interno da empresa: lançar pagamentos e recebimentos, lembrar vencimentos, fazer fechamentos e programar pagamentos a fornecedores. Os dados não são vendidos nem usados para publicidade.</p>
<h2>Com quem compartilhamos</h2>
<p>Os dados são processados pela Meta (WhatsApp Business Platform), pela Anthropic (modelo de IA que interpreta as mensagens) e pela Railway (hospedagem do servidor), apenas para o funcionamento do serviço. Não há compartilhamento com outros terceiros, salvo obrigação legal.</p>
<h2>Armazenamento e segurança</h2>
<p>Os registros ficam em servidor protegido, com acesso restrito aos responsáveis da empresa, pelo tempo necessário ao controle financeiro e às obrigações fiscais.</p>
<h2>Seus direitos e exclusão de dados</h2>
<p>Você pode pedir acesso, correção ou exclusão dos seus dados a qualquer momento, nos termos da LGPD (Lei 13.709/2018), pelo e-mail areiaepedrametro@hotmail.com ou respondendo &quot;excluir meus dados&quot; ao próprio WhatsApp do Financeiro. O pedido é atendido em até 15 dias.</p>
<h2>Contato</h2>
<p>R H Marchesini Neves Materiais de Construção – CNPJ 51.226.851/0001-98 – Rua Lúcio de Mendonça, 247, Vila Nina, São Paulo/SP, CEP 02833-000 – areiaepedrametro@hotmail.com</p>
</body></html>"""


@app.get("/privacidade", response_class=HTMLResponse)
async def privacidade():
    return PAGINA_PRIVACIDADE


@app.get("/exclusao-de-dados", response_class=HTMLResponse)
async def exclusao_dados():
    return PAGINA_PRIVACIDADE


@app.get("/webhook")
def verificar(request: Request):
    """A Meta chama esta rota uma vez para validar o webhook."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == config.WA_VERIFY_TOKEN:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403, "token inválido")


@app.post("/webhook")
async def receber(request: Request, bg: BackgroundTasks):
    corpo = await request.body()
    if not whatsapp.assinatura_valida(corpo, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(401, "assinatura inválida")
    payload = await request.json()
    for m in whatsapp.extrair_mensagens(payload):
        bg.add_task(processar, m)
    return {"ok": True}  # responde rápido; o processamento continua em segundo plano


COMANDO_FECHAMENTO = re.compile(r"^\s*fechamento(\s+(\d{1,2})/(\d{4}))?\s*$", re.I)


async def processar(m: dict):
    # padroniza o número de quem mandou para o formato cadastrado em ALLOWED_NUMBERS
    numero = config.ALLOWED_CHAVE.get(config.chave_numero(m["de"]), m["de"])
    m["de"] = numero
    externo = numero not in config.ALLOWED
    if externo:
        f = fornecedores.por_numero(numero)
        nome = (f or {}).get("nome") or m.get("nome") or numero
    else:
        nome = config.ALLOWED[numero]
    lock = _locks.setdefault(numero, asyncio.Lock())
    async with lock:  # uma mensagem por vez para cada pessoa
        if db.mensagem_ja_processada(m["id"]):
            return  # a Meta às vezes reenvia o mesmo webhook
        try:
            await whatsapp.marcar_lida(m["id"])
            # comando direto: "fechamento" ou "fechamento 12/2026"
            cmd = COMANDO_FECHAMENTO.match(m.get("texto") or "") if (m["tipo"] == "text" and not externo) else None
            if cmd:
                hoje = tools.hoje()
                mes, ano = (int(cmd.group(2)), int(cmd.group(3))) if cmd.group(1) else (hoje.month, hoje.year)
                db.salvar_mensagem(numero, "user", [{"type": "text", "text": m["texto"]}], m["id"])
                await whatsapp.enviar_texto(numero, f"Gerando o fechamento de {mes:02d}/{ano}…")
                await relatorios.enviar_fechamento(ano, mes, para=[numero])
                return

            midia = None
            texto = m.get("texto")
            if m.get("media_id"):
                dados, mime = await whatsapp.baixar_midia(m["media_id"])
                if m["tipo"] == "audio":
                    transcrito = await agent.transcrever_audio(dados, mime)
                    texto = f"[áudio transcrito] {transcrito}" if transcrito else None
                    if not texto:
                        await whatsapp.enviar_texto(numero, "Não consegui entender o áudio. Pode mandar de novo ou por texto?")
                        return
                else:
                    midia = (dados, mime)
            fornecedores.midia_atual.set(midia)  # para repassar comprovante (ex.: vale do funcionário)
            conteudo = agent.montar_conteudo(texto, midia, m["tipo"], m.get("arquivo"))
            resposta = await asyncio.to_thread(agent.responder, numero, nome, conteudo, m["id"], externo)
            if resposta:
                await whatsapp.enviar_texto(numero, resposta)
            await relatorios.enviar_fila()  # avisos gerados pelas ferramentas (cadastros, cobranças, fretes)
        except Exception:
            log.exception("erro processando mensagem %s", m.get("id"))
            await whatsapp.enviar_texto(numero, "⚠️ Deu um erro aqui. Pode mandar de novo daqui a pouco?")
