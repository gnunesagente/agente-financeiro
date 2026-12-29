"""Configuração lida das variáveis de ambiente (nunca coloque chaves no código)."""
import os


def _list(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [x.strip() for x in raw.split(",") if x.strip()]


# --- WhatsApp Cloud API (Meta) ---
WA_TOKEN = os.getenv("WA_TOKEN", "")                  # token permanente do app da Meta
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "")  # ID do número do Financeiro
WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")    # senha que você inventa p/ validar o webhook
WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")        # para conferir a assinatura do webhook
WA_API_VERSION = os.getenv("WA_API_VERSION", "v21.0")
WA_WABA_ID = os.getenv("WA_WABA_ID", "1101833462936029")  # ID da conta do WhatsApp Business
# Template aprovado na Meta para mandar avisos fora da janela de 24h (1 variável {{1}} com o texto)
WA_TEMPLATE_AVISO = os.getenv("WA_TEMPLATE_AVISO", "aviso_financeiro")
WA_TEMPLATE_LANG = os.getenv("WA_TEMPLATE_LANG", "pt_BR")

# Números autorizados (formato 5511999999999), separados por vírgula
# Ex.: ALLOWED_NUMBERS=55119XXXXXXXX:Renan,55119YYYYYYYY:Grinho
ALLOWED = {}
for item in _list("ALLOWED_NUMBERS"):
    num, _, nome = item.partition(":")
    ALLOWED[num.strip()] = (nome or num).strip()



def chave_numero(n: str) -> str:
    """Número só com dígitos e sem o 9 do celular BR (a Meta às vezes manda com, às vezes sem)."""
    d = "".join(c for c in str(n) if c.isdigit())
    if d.startswith("55") and len(d) == 13 and d[4] == "9":
        d = d[:4] + d[5:]
    return d


ALLOWED_CHAVE = {chave_numero(k): k for k in ALLOWED}

# --- Claude (Anthropic) ---
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")

# --- Transcrição de áudio (opcional) ---
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
WHISPER_MODELO = os.getenv("WHISPER_MODELO", "small")  # tiny, base, small (local, sem chave)

# --- Banco de dados ---
DB_PATH = os.getenv("DB_PATH", "/data/financeiro.db")

# --- Agenda ---
TZ = os.getenv("TZ_AGENDA", "America/Sao_Paulo")
HORA_AVISO = int(os.getenv("HORA_AVISO", "7"))
