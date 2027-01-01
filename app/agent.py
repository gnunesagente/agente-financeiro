"""O cérebro: manda a mensagem para o Claude, executa as ferramentas e devolve a resposta."""
import base64
import json
import asyncio
import os
import shutil
import tempfile
import threading
import logging
from pathlib import Path

import anthropic
import httpx

from . import config, db, fornecedores, tools

log = logging.getLogger("agent")
PROMPT_BASE = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")
PROMPT_EXTERNO = (Path(__file__).parent / "prompt_externo.md").read_text(encoding="utf-8")
TOOLS_ADMIN = tools.TOOLS + fornecedores.TOOLS_ADMIN
_client = None

DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


_modelo = None


def modelo() -> str:
    """Usa CLAUDE_MODEL se existir na conta; senão escolhe o Sonnet mais novo disponível."""
    global _modelo
    if _modelo:
        return _modelo
    try:
        ids = [m.id for m in client().models.list(limit=100)]
        log.info("Modelos disponíveis: %s", ids)
        if config.CLAUDE_MODEL in ids:
            _modelo = config.CLAUDE_MODEL
        else:
            _modelo = next((i for i in ids if "sonnet" in i), ids[0])
            log.warning("CLAUDE_MODEL %s não existe; usando %s", config.CLAUDE_MODEL, _modelo)
    except Exception as e:
        log.warning("Não consegui listar os modelos (%s); usando %s", e, config.CLAUDE_MODEL)
        return config.CLAUDE_MODEL
    return _modelo


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


def system_prompt(nome_usuario: str, base: str | None = None) -> str:
    agora = tools.agora()
    return ((base or PROMPT_BASE)
            + f"\n\n## Contexto desta conversa\n- Hoje é {DIAS[agora.weekday()]}, "
              f"{agora.strftime('%d/%m/%Y %H:%M')} (horário de Brasília).\n"
              f"- Você está falando com: **{nome_usuario}**.\n"
              "- Use as ferramentas para gravar e consultar. Nunca diga que lançou algo sem ter chamado a ferramenta.\n")


_whisper = None
_whisper_lock = threading.Lock()


def _whisper_local():
    """Carrega o Whisper local (faster-whisper) uma vez; o modelo fica salvo no volume /data."""
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            # baixa no disco do container (o volume /data é pequeno e guarda só o banco)
            antigo = os.path.join(os.path.dirname(config.DB_PATH) or ".", "whisper")
            shutil.rmtree(antigo, ignore_errors=True)
            pasta = os.getenv("WHISPER_DIR", "/tmp/whisper")
            os.environ.setdefault("HF_HOME", "/tmp/hf")
            _whisper = WhisperModel(config.WHISPER_MODELO, device="cpu", compute_type="int8", download_root=pasta)
            log.info("Whisper local carregado (%s)", config.WHISPER_MODELO)
        return _whisper


def _transcrever_local(dados: bytes) -> str | None:
    with tempfile.NamedTemporaryFile(suffix=".ogg") as f:
        f.write(dados)
        f.flush()
        segmentos, _ = _whisper_local().transcribe(f.name, language="pt", beam_size=1, vad_filter=True)
        texto = " ".join(s.text.strip() for s in segmentos).strip()
    return texto or None


async def transcrever_audio(dados: bytes, mime: str) -> str | None:
    """Transcreve o áudio: usa OpenAI se tiver chave; senão, Whisper local no próprio servidor."""
    if config.OPENAI_API_KEY:
        ext = "ogg" if "ogg" in mime else mime.split("/")[-1]
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post("https://api.openai.com/v1/audio/transcriptions",
                             headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                             data={"model": "whisper-1", "language": "pt"},
                             files={"file": (f"audio.{ext}", dados, mime)})
        if r.status_code < 400:
            return r.json().get("text")
        log.error("transcrição OpenAI falhou: %s", r.text)
    try:
        return await asyncio.to_thread(_transcrever_local, dados)
    except Exception:
        log.exception("transcrição local falhou")
        return None


def montar_conteudo(texto: str | None, midia: tuple[bytes, str] | None, tipo: str, arquivo: str | None) -> list:
    blocos = []
    if midia:
        dados, mime = midia
        b64 = base64.standard_b64encode(dados).decode()
        if mime.startswith("image/"):
            mime_ok = mime if mime in ("image/jpeg", "image/png", "image/gif", "image/webp") else "image/jpeg"
            blocos.append({"type": "image", "source": {"type": "base64", "media_type": mime_ok, "data": b64}})
        elif mime == "application/pdf":
            blocos.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}})
        else:
            blocos.append({"type": "text", "text": f"[arquivo recebido: {arquivo or mime} — formato não suportado]"})
    rotulo = {"image": "Foto enviada", "document": f"Documento enviado ({arquivo or ''})"}.get(tipo)
    if texto:
        blocos.append({"type": "text", "text": texto})
    elif rotulo:
        blocos.append({"type": "text", "text": f"[{rotulo}, sem legenda]"})
    return blocos or [{"type": "text", "text": "[mensagem vazia]"}]


def _executar_admin(nome_tool, args, autor):
    if nome_tool in fornecedores.EXEC_ADMIN:
        try:
            return fornecedores.EXEC_ADMIN[nome_tool](args or {}, autor)
        except Exception as e:
            return {"ok": False, "erro": str(e)}
    return tools.executar(nome_tool, args, autor)


def contexto_externo(numero: str) -> tuple[str, list, callable]:
    """Prompt, ferramentas e executor para quem NÃO é dono (fornecedor/freteiro/desconhecido)."""
    f = fornecedores.por_numero(numero)
    if f and f["status"] == "aprovado" and f["tipo"] == fornecedores.FUNCIONARIO:
        situacao = (f"- Esta pessoa é **FUNCIONÁRIO cadastrado**: {f['nome']}.\n"
                    "- Ela só pode PEDIR VALE (`pedir_vale`) e ver os próprios pedidos/vales (`meus_pedidos_vale`).\n"
                    "- Ao pedir vale, responda exatamente com o texto de `mensagem_para_funcionario` que a ferramenta devolver.\n"
                    "- Nunca diga se tem dinheiro em caixa, nem fale de outros funcionários ou valores da empresa.\n"
                    "- Não aceita notas/boletos de funcionário; outros assuntos: \"Vou passar para o Renan.\"")
        ferramentas = fornecedores.TOOLS_FUNCIONARIO
    elif f and f["status"] == "aprovado":
        situacao = (f"- Esta pessoa é um **{f['tipo']} CADASTRADO e APROVADO**: {f['nome']} (CPF/CNPJ {f['documento'] or '-'}).\n"
                    "- Pode receber notas, boletos, cobranças e (se freteiro) as entregas.")
        ferramentas = fornecedores.TOOLS_FORNECEDOR
    elif f and f["status"] in ("recusado", "bloqueado"):
        situacao = "- Este número foi RECUSADO. Responda apenas: \"Obrigado pelo contato. Por favor, fale diretamente com o Renan.\""
        ferramentas = []
    else:
        situacao = ("- Este número **NÃO está cadastrado**" + (" (cadastro aguardando aprovação)" if f else "") + ".\n"
                    "- NÃO aceite nem registre notas/boletos. Peça os dados de cadastro e use `solicitar_cadastro`.")
        ferramentas = fornecedores.TOOLS_EXTERNO_CADASTRO
    base = PROMPT_EXTERNO + "\n\n## Quem está falando\n" + situacao
    return base, ferramentas, (lambda n, a, _autor: fornecedores.executar_externo(n, a, numero))


def responder(numero: str, nome: str, conteudo: list, wa_id: str | None = None, externo: bool = False) -> str:
    """Roda o ciclo Claude ↔ ferramentas e devolve o texto final para mandar no WhatsApp."""
    if externo:
        base, ferramentas, executor = contexto_externo(numero)
    else:
        base, ferramentas, executor = PROMPT_BASE, TOOLS_ADMIN, _executar_admin
    msgs = db.historico(numero)
    msgs.append({"role": "user", "content": conteudo})
    # salva a mensagem do usuário (imagens ficam fora do histórico salvo, só o texto)
    db.salvar_mensagem(numero, "user", [b for b in conteudo if b.get("type") == "text"], wa_id)

    for _ in range(10):  # limite de rodadas de ferramenta
        kw = {"tools": ferramentas} if ferramentas else {}
        resp = client().messages.create(
            model=modelo(), max_tokens=16000,   # inclui o raciocínio do modelo: com 2000 a resposta saía vazia
            system=system_prompt(nome, base), messages=msgs, **kw,
        )
        if resp.stop_reason == "pause_turn":
            msgs.append({"role": "assistant", "content": [b.model_dump() for b in resp.content]})
            continue
        if resp.stop_reason != "tool_use":
            texto = "\n".join(b.text for b in resp.content if b.type == "text").strip()
            if not texto:
                log.warning("resposta vazia do modelo (stop_reason=%s)", resp.stop_reason)
                texto = "Recebi, mas não consegui montar a resposta. Pode mandar de novo?"
            db.salvar_mensagem(numero, "assistant", texto)
            return texto
        msgs.append({"role": "assistant", "content": [b.model_dump() for b in resp.content]})
        resultados = []
        for b in resp.content:
            if b.type == "tool_use":
                res = executor(b.name, b.input, nome)
                log.info("tool %s %s -> %s", b.name, b.input, str(res)[:300])
                resultados.append({"type": "tool_result", "tool_use_id": b.id,
                                   "content": json.dumps(res, ensure_ascii=False, default=str)})
        msgs.append({"role": "user", "content": resultados})
    return "Não consegui terminar esse lançamento. Pode mandar de novo?"


def gerar_texto(instrucao: str, dados: dict) -> str:
    """Usado pelos relatórios automáticos (avisos do dia e fechamento)."""
    resp = client().messages.create(
        model=modelo(), max_tokens=16000, system=system_prompt("relatório automático"),
        messages=[{"role": "user", "content": f"{instrucao}\n\nDADOS (JSON):\n{json.dumps(dados, ensure_ascii=False, default=str)}"}],
    )
    return "\n".join(b.text for b in resp.content if b.type == "text").strip()
