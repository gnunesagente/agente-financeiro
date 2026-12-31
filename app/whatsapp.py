"""Comunicação com a WhatsApp Cloud API (Meta)."""
import hashlib
import hmac
import logging

import httpx

from . import config

log = logging.getLogger("whatsapp")
GRAPH = "https://graph.facebook.com"


def _url(path: str) -> str:
    return f"{GRAPH}/{config.WA_API_VERSION}/{path}"


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.WA_TOKEN}"}


def assinatura_valida(corpo: bytes, assinatura: str | None) -> bool:
    """Confere o cabeçalho X-Hub-Signature-256 enviado pela Meta."""
    if not config.WA_APP_SECRET:
        return True  # sem segredo configurado (ambiente de teste)
    if not assinatura or not assinatura.startswith("sha256="):
        return False
    esperado = hmac.new(config.WA_APP_SECRET.encode(), corpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, assinatura.split("=", 1)[1])


def extrair_mensagens(payload: dict) -> list[dict]:
    """Transforma o webhook da Meta numa lista simples de mensagens recebidas."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            # trava: só atende mensagens que chegaram no número do Financeiro
            pid = (value.get("metadata") or {}).get("phone_number_id")
            if config.WA_PHONE_NUMBER_ID and pid and pid != config.WA_PHONE_NUMBER_ID:
                continue
            nomes = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                tipo = m.get("type")
                item = {"id": m.get("id"), "de": m.get("from"), "nome": nomes.get(m.get("from")),
                        "tipo": tipo, "texto": None, "media_id": None, "mime": None, "arquivo": None}
                if tipo == "text":
                    item["texto"] = m["text"].get("body")
                elif tipo in ("image", "document", "audio", "video", "sticker"):
                    obj = m.get(tipo, {})
                    item["media_id"] = obj.get("id")
                    item["mime"] = obj.get("mime_type")
                    item["texto"] = obj.get("caption")
                    item["arquivo"] = obj.get("filename")
                elif tipo == "interactive":
                    inter = m.get("interactive", {})
                    item["texto"] = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title")
                elif tipo == "button":
                    item["texto"] = m.get("button", {}).get("text")
                out.append(item)
    return out


async def baixar_midia(media_id: str) -> tuple[bytes, str]:
    async with httpx.AsyncClient(timeout=60) as c:
        meta = (await c.get(_url(media_id), headers=_headers())).json()
        r = await c.get(meta["url"], headers=_headers())
        r.raise_for_status()
        return r.content, meta.get("mime_type", "application/octet-stream")


async def enviar_texto(para: str, texto: str):
    # WhatsApp aceita até 4096 caracteres por mensagem
    partes = [texto[i:i + 4000] for i in range(0, len(texto), 4000)] or [""]
    async with httpx.AsyncClient(timeout=30) as c:
        for p in partes:
            r = await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/messages"), headers=_headers(), json={
                "messaging_product": "whatsapp", "to": para, "type": "text",
                "text": {"body": p, "preview_url": False},
            })
            if r.status_code >= 400:
                log.error("erro ao enviar texto: %s %s", r.status_code, r.text)
                return r
    return r


async def enviar_aviso(para: str, texto: str):
    """Aviso proativo (fora da janela de 24h) usando template aprovado.
    O template deve ter UMA variável no corpo: {{1}}.
    Se falhar (ex.: dentro da janela), tenta como texto normal."""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/messages"), headers=_headers(), json={
            "messaging_product": "whatsapp", "to": para, "type": "template",
            "template": {
                "name": config.WA_TEMPLATE_AVISO,
                "language": {"code": config.WA_TEMPLATE_LANG},
                "components": [{"type": "body", "parameters": [{"type": "text", "text": texto[:1000]}]}],
            },
        })
    if r.status_code >= 400:
        log.warning("template falhou (%s), tentando texto: %s", r.status_code, r.text)
        return await enviar_texto(para, texto)
    return r


async def enviar_documento(para: str, conteudo: bytes, nome: str, legenda: str = "", mime="application/pdf"):
    async with httpx.AsyncClient(timeout=60) as c:
        up = await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/media"), headers=_headers(),
                          data={"messaging_product": "whatsapp", "type": mime},
                          files={"file": (nome, conteudo, mime)})
        up.raise_for_status()
        media_id = up.json()["id"]
        return await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/messages"), headers=_headers(), json={
            "messaging_product": "whatsapp", "to": para, "type": "document",
            "document": {"id": media_id, "filename": nome, "caption": legenda[:1000]},
        })


async def enviar_midia(para: str, conteudo: bytes, mime: str, nome: str, legenda: str = ""):
    """Manda imagem (foto do comprovante) ou documento (PDF) com legenda."""
    if not mime.startswith("image/"):
        return await enviar_documento(para, conteudo, nome, legenda, mime)
    async with httpx.AsyncClient(timeout=60) as c:
        up = await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/media"), headers=_headers(),
                          data={"messaging_product": "whatsapp", "type": mime},
                          files={"file": (nome, conteudo, mime)})
        up.raise_for_status()
        return await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/messages"), headers=_headers(), json={
            "messaging_product": "whatsapp", "to": para, "type": "image",
            "image": {"id": up.json()["id"], "caption": legenda[:1000]},
        })


async def marcar_lida(message_id: str):
    async with httpx.AsyncClient(timeout=15) as c:
        await c.post(_url(f"{config.WA_PHONE_NUMBER_ID}/messages"), headers=_headers(), json={
            "messaging_product": "whatsapp", "status": "read", "message_id": message_id})
