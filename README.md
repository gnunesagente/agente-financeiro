# Agente Financeiro – Renan / G NUNES

Agente de WhatsApp (API oficial da Meta) que recebe notas, cupons, comprovantes, boletos e recados
do Renan e do Grinho, lança tudo num banco de dados, avisa os vencimentos e faz o fechamento do mês.

## Como funciona
```
WhatsApp (número do Financeiro)
   │  foto / PDF / texto / áudio
   ▼
Meta Cloud API ──webhook──▶ este servidor (FastAPI)
                               │  lê a mensagem e baixa o anexo
                               ├─▶ Claude (API Anthropic): entende e chama as ferramentas
                               │      registrar_lancamento, registrar_vale, registrar_conta_pagar, ...
                               ├─▶ SQLite (/data/financeiro.db)
                               └─▶ responde no WhatsApp
Agenda interna:
  07:00 todo dia   → vencimentos de hoje e amanhã (a pagar e a receber)
  07:05 segunda    → vencimentos da semana
  18:00 último dia → fechamento do mês (texto + PDF)
  17:00 quinta     → fechamento de cada freteiro, para aprovação
  07:05 segunda    → fechamento da semana + cobranças de fornecedor a confirmar
Comando manual: mandar "fechamento" ou "fechamento 12/2026"
```

## Quem fala com o agente
| Quem | O que pode fazer |
|---|---|
| Renan e Grinho (`ALLOWED_NUMBERS`) | Tudo: lançar, consultar, aprovar cadastros, confirmar cobranças, aprovar fretes |
| Fornecedor/freteiro **aprovado** | Só enviar nota/boleto/cobrança e (freteiro) entregas. Não vê nada interno |
| Número **desconhecido** | Só pode pedir cadastro (nome, CPF/CNPJ, Pix, banco). Documentos são recusados até a aprovação |

Proteções: cobrança de fornecedor entra como *a confirmar*; boleto com CPF/CNPJ diferente do cadastro gera ⚠️;
troca de Pix/conta nunca é feita sem aprovação dos donos (confirmar por ligação).

## Arquivos
- `app/prompt.md` – as regras do agente (é aqui que a gente corrige o comportamento).
- `app/tools.py` – ferramentas que o Claude usa para gravar/consultar.
- `app/main.py` – servidor e webhook. Só responde aos números de `ALLOWED_NUMBERS`.
- `app/relatorios.py` – avisos e fechamento em PDF.
- `app/whatsapp.py` – envio/recebimento pela Cloud API.
- `app/fornecedores.py` – cadastro com aprovação, cobranças de fornecedor e fechamento semanal de fretes.
- `app/prompt_externo.md` – regras de atendimento para fornecedores/freteiros.
- `tests/` – testes sem internet (`python3 tests/test_fluxo.py` e `python3 tests/test_fornecedores.py`).

## Passo a passo para colocar no ar
1. **Chip novo** para o Financeiro (não pode estar ativo no app do WhatsApp).
2. **Meta for Developers** (developers.facebook.com) → Criar app → tipo *Empresa* → adicionar produto **WhatsApp**.
   - Em *Configuração da API*: adicionar o número novo e confirmar por SMS.
   - Copiar o **Phone number ID** → `WA_PHONE_NUMBER_ID`.
   - Criar um **token permanente** (Usuário do sistema no Gerenciador de Negócios, permissão `whatsapp_business_messaging`) → `WA_TOKEN`.
   - Em *Configurações do app → Básico*: copiar a **Chave secreta do app** → `WA_APP_SECRET`.
   - Criar um **modelo de mensagem** (categoria *Utilidade*), nome `aviso_financeiro`, idioma pt_BR, corpo: `{{1}}`.
3. **Anthropic** (console.anthropic.com) → cadastrar forma de pagamento → *API Keys* → `ANTHROPIC_API_KEY`.
4. **GitHub**: subir esta pasta num repositório privado (conta gnunesagente).
5. **Railway** (railway.app) → *New Project* → *Deploy from GitHub repo* → escolher o repositório.
   - *Variables*: cadastrar as variáveis do `.env.example`.
   - *Volumes*: criar um volume montado em `/data` (é onde fica o banco).
   - *Settings → Networking*: gerar o domínio público (ex.: `https://agente-financeiro.up.railway.app`).
6. De volta na Meta → WhatsApp → *Configuração* → **Webhook**:
   - URL: `https://SEU-DOMINIO/webhook`  •  Token de verificação: o mesmo de `WA_VERIFY_TOKEN`.
   - Assinar o campo **messages**.
7. Mandar "oi" do celular do Renan para o número do Financeiro. 

## Segurança
- Chaves só nas variáveis do servidor; o `.env` nunca vai para o GitHub (`.gitignore`).
- Webhook confere a assinatura da Meta (`WA_APP_SECRET`).
- Números fora de `ALLOWED_NUMBERS` são ignorados sem resposta.
- O agente não faz pagamentos: só registra e avisa.
