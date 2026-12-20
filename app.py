import os
import re
import json
import logging
from collections import defaultdict, deque

import requests
import psycopg
from flask import Flask, request, jsonify
from anthropic import Anthropic

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("riqueza")

app = Flask(__name__)

# ---------- Configuração (variáveis de ambiente no Railway) ----------
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
WHATSAPP_TOKEN = os.environ["WHATSAPP_TOKEN"]
PHONE_NUMBER_ID = os.environ["WHATSAPP_PHONE_NUMBER_ID"]
VERIFY_TOKEN = os.environ["WHATSAPP_VERIFY_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]  # o Railway cria essa variável ao adicionar o Postgres
# Só a mamãe pode usar. Números separados por vírgula, só dígitos com DDI 55. Ex: 5511993367988
ALLOWED_NUMBERS = {n.strip() for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()}
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5")

client = Anthropic(api_key=ANTHROPIC_API_KEY)

# Carrega o "cérebro" (system prompt base, sem fatos de empreendimento).
with open("cerebro.md", "r", encoding="utf-8") as f:
    SYSTEM_PROMPT = f.read()

# Histórico curto por remetente. Em memória: zera se o Railway reiniciar (ok).
HISTORY = defaultdict(lambda: deque(maxlen=12))

GRAPH_URL = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"


# ======================================================================
# BANCO DE DADOS — fichas de empreendimentos (permanentes no Postgres)
# ======================================================================

def db():
    return psycopg.connect(DATABASE_URL)


def init_db():
    """Cria as tabelas na primeira vez. Roda sozinho ao subir o app."""
    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS empreendimentos (
                owner   TEXT NOT NULL,      -- número da Sarah
                nome    TEXT NOT NULL,      -- ex: "TOM Paraíso"
                ficha   TEXT NOT NULL,      -- os dados em texto livre
                PRIMARY KEY (owner, nome)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ativo (
                owner TEXT PRIMARY KEY,     -- número da Sarah
                nome  TEXT NOT NULL         -- empreendimento ativo no momento
            );
        """)
        conn.commit()


def salvar_ficha(owner: str, nome: str, ficha: str):
    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO empreendimentos (owner, nome, ficha) VALUES (%s, %s, %s)
            ON CONFLICT (owner, nome) DO UPDATE SET ficha = EXCLUDED.ficha;
        """, (owner, nome, ficha))
        conn.commit()


def anexar_ficha(owner: str, nome: str, extra: str) -> bool:
    """Acrescenta informação a uma ficha existente. Retorna False se não existir."""
    atual = ler_ficha(owner, nome)
    if atual is None:
        return False
    salvar_ficha(owner, nome, (atual + "\n" + extra).strip())
    return True


def ler_ficha(owner: str, nome: str):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT ficha FROM empreendimentos WHERE owner=%s AND lower(nome)=lower(%s);",
            (owner, nome),
        )
        row = cur.fetchone()
        return row[0] if row else None


def nome_real(owner: str, nome: str):
    """Devolve o nome como foi salvo (case correto) se existir."""
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT nome FROM empreendimentos WHERE owner=%s AND lower(nome)=lower(%s);",
            (owner, nome),
        )
        row = cur.fetchone()
        return row[0] if row else None


def listar_empreendimentos(owner: str):
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT nome FROM empreendimentos WHERE owner=%s ORDER BY nome;", (owner,))
        return [r[0] for r in cur.fetchall()]


def definir_ativo(owner: str, nome: str):
    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO ativo (owner, nome) VALUES (%s, %s)
            ON CONFLICT (owner) DO UPDATE SET nome = EXCLUDED.nome;
        """, (owner, nome))
        conn.commit()


def get_ativo(owner: str):
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT nome FROM ativo WHERE owner=%s;", (owner,))
        row = cur.fetchone()
        return row[0] if row else None


# ======================================================================
# WhatsApp + Claude
# ======================================================================

def send_whatsapp(to: str, text: str) -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": text[:4000]},
    }
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    log.info("→ RIQUEZA PARA %s: %s", to, text[:400])
    r = requests.post(GRAPH_URL, json=payload, headers=headers, timeout=30)
    if r.status_code >= 300:
        log.error("Erro ao enviar WhatsApp para %s: %s %s", to, r.status_code, r.text)
    else:
        log.info("Meta ACEITOU envio para %s. Resposta da Meta: %s", to, r.text)


def extrair_ficha_com_ia(texto: str):
    """
    A Sarah escreve o cadastro em linguagem livre; a Claude extrai nome + ficha
    organizada. Retorna (nome, ficha) ou (None, None) se não der.
    """
    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=800,
            system=(
                "Você extrai dados de um empreendimento imobiliário do texto da corretora. "
                "Responda SOMENTE um JSON {\"nome\": \"...\", \"ficha\": \"...\"}. "
                "nome = nome curto do empreendimento. ficha = os dados organizados em tópicos "
                "curtos (localização, tipologias/metragens, lazer, vaga, endereço do stand, "
                "status, condições — só o que o texto trouxer, sem inventar nada)."
            ),
            messages=[{"role": "user", "content": texto}],
        )
        raw = "".join(b.text for b in resp.content if b.type == "text").strip()
        raw = re.sub(r"^```(json)?|```$", "", raw, flags=re.MULTILINE).strip()
        data = json.loads(raw)
        nome = (data.get("nome") or "").strip()
        ficha = (data.get("ficha") or "").strip()
        return (nome, ficha) if nome and ficha else (None, None)
    except Exception:
        log.exception("Erro extraindo ficha")
        return (None, None)


def ask_riqueza(sender: str, user_text: str) -> str:
    """Chama a Claude com cérebro + ficha do empreendimento ativo + histórico."""
    ativo = get_ativo(sender)
    ficha = ler_ficha(sender, ativo) if ativo else None

    if ficha:
        contexto = (
            f"\n\n## EMPREENDIMENTO ATIVO: {ativo}\n"
            f"Use SOMENTE estes dados como fatos deste empreendimento. "
            f"Se o cliente precisar de algo que não está aqui, NÃO invente — "
            f"peça esse dado à Sarah.\n\n{ficha}"
        )
    else:
        contexto = (
            "\n\n## NENHUM EMPREENDIMENTO ATIVO\n"
            "A Sarah ainda não disse de qual empreendimento é esta conversa. "
            "Se a mensagem precisar de fatos do empreendimento (metragem, endereço, lazer, "
            "preço), pergunte a ela de qual empreendimento se trata antes de escrever a "
            "mensagem final. Técnica de venda e tom você já pode aplicar."
        )

    system = SYSTEM_PROMPT + contexto
    history = HISTORY[sender]
    history.append({"role": "user", "content": user_text})
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=1500, system=system, messages=list(history),
        )
        answer = "".join(b.text for b in resp.content if b.type == "text").strip()
    except Exception:
        log.exception("Erro na Claude API")
        history.pop()
        return "Ops, tive um probleminha pra pensar aqui 😅 Me manda de novo?"
    history.append({"role": "assistant", "content": answer})
    return answer


# ======================================================================
# Comandos de empreendimento (interpretados antes de acionar a Riqueza)
# ======================================================================

def tratar_comando(sender: str, text: str):
    """
    Retorna uma string de resposta se o texto for um comando de empreendimento,
    ou None se for uma conversa normal (que vai pra Riqueza).
    """
    t = text.strip()
    low = t.lower()

    # Ajuda
    if low in ("ajuda", "/ajuda", "comandos", "/help", "help"):
        return (
            "Oi, sou a Riqueza 💬 Como me usar:\n\n"
            "• *Me conte a situação do cliente* e eu monto a mensagem.\n"
            "• *salvar empreendimento <nome>: <dados>* — cadastro um empreendimento.\n"
            "• *usar <nome>* — escolho de qual empreendimento falamos.\n"
            "• *empreendimentos* — listo os que você cadastrou.\n"
            "• *ficha* — mostro os dados do empreendimento ativo.\n"
            "• *adicionar: <info>* — acrescento um dado ao empreendimento ativo.\n"
            "• *novo* — começo um cliente do zero."
        )

    # Listar
    if low in ("empreendimentos", "/empreendimentos", "listar", "meus empreendimentos"):
        nomes = listar_empreendimentos(sender)
        if not nomes:
            return ("Você ainda não cadastrou nenhum empreendimento. "
                    "Manda assim: *salvar empreendimento TOM Paraíso: studios de 25 a 43m²...*")
        ativo = get_ativo(sender)
        linhas = [f"• {n}" + (" ✅ (ativo)" if n == ativo else "") for n in nomes]
        return "Seus empreendimentos:\n" + "\n".join(linhas)

    # Mostrar ficha ativa
    if low in ("ficha", "/ficha", "dados"):
        ativo = get_ativo(sender)
        if not ativo:
            return "Nenhum empreendimento ativo. Use *usar <nome>* para escolher um."
        ficha = ler_ficha(sender, ativo)
        return f"📋 *{ativo}*\n\n{ficha}"

    # Salvar empreendimento: "salvar empreendimento <nome>: <dados>"
    m = re.match(r"^(salvar|cadastrar)\s+empreendimento\b[:\s]*(.+)", t, re.IGNORECASE | re.DOTALL)
    if m:
        corpo = m.group(2).strip()
        nome, ficha = extrair_ficha_com_ia(corpo)
        if not nome:
            return ("Não consegui entender os dados 😅 Tenta assim: "
                    "*salvar empreendimento TOM Paraíso: studios de 25 a 43m², Paraíso, "
                    "sem vaga, stand na R. Eliseu Guilherme 490*")
        salvar_ficha(sender, nome, ficha)
        definir_ativo(sender, nome)
        return (f"✅ Empreendimento *{nome}* salvo e ativado!\n\n📋 Ficha:\n{ficha}\n\n"
                "Pode mandar a situação do cliente que eu uso esses dados. "
                "Se faltar algo, é só *adicionar: <info>*.")

    # Adicionar info à ficha ativa: "adicionar: <info>"
    m = re.match(r"^(adicionar|acrescentar|add)\b[:\s]*(.+)", t, re.IGNORECASE | re.DOTALL)
    if m:
        ativo = get_ativo(sender)
        if not ativo:
            return "Nenhum empreendimento ativo pra adicionar. Use *usar <nome>* primeiro."
        if anexar_ficha(sender, ativo, m.group(2).strip()):
            return f"✅ Adicionado à ficha do *{ativo}*."
        return "Não achei a ficha ativa 😅"

    # Trocar empreendimento ativo: "usar <nome>" / "falar do <nome>" / "mudar para <nome>"
    m = re.match(r"^(usar|usa|ativar|muda(?:r)? para|falar do|falando do)\s+(.+)", t, re.IGNORECASE)
    if m:
        pedido = m.group(2).strip().strip('"').strip("'")
        real = nome_real(sender, pedido)
        if real:
            definir_ativo(sender, real)
            HISTORY[sender].clear()  # novo empreendimento = novo contexto
            return f"✅ Agora estamos falando do *{real}*. Me conta a situação do cliente."
        nomes = listar_empreendimentos(sender)
        dica = ("\nVocê tem: " + ", ".join(nomes)) if nomes else ""
        return (f"Não encontrei um empreendimento chamado \"{pedido}\". "
                f"Cadastre com *salvar empreendimento {pedido}: <dados>*.{dica}")

    return None  # não é comando → vai pra Riqueza


# ======================================================================
# Webhook
# ======================================================================

@app.get("/webhook")
def verify():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge, 200
    return "Forbidden", 403


@app.post("/webhook")
def webhook():
    data = request.get_json(silent=True) or {}
    try:
        value = data["entry"][0]["changes"][0]["value"]
        if "messages" not in value:
            for st in value.get("statuses", []):
                log.info("STATUS de entrega para %s: %s | erros=%s",
                         st.get("recipient_id"), st.get("status"), st.get("errors"))
            return jsonify(status="ok"), 200

        msg = value["messages"][0]
        sender = msg["from"]
        wa_id = (value.get("contacts") or [{}])[0].get("wa_id")
        log.info("← CHEGOU de from=%s wa_id=%s", sender, wa_id)

        if ALLOWED_NUMBERS and sender not in ALLOWED_NUMBERS:
            log.warning("Número não autorizado ignorado: %s", sender)
            return jsonify(status="ignored"), 200

        if msg.get("type") != "text":
            send_whatsapp(sender, "Por enquanto eu só entendo texto 🙂 Me descreve a situação do cliente por escrito.")
            return jsonify(status="ok"), 200

        text = msg["text"]["body"].strip()
        log.info("← MENSAGEM de %s: %s", sender, text)

        if text.lower() in ("novo", "novo cliente", "/novo", "limpar", "recomeçar"):
            HISTORY[sender].clear()
            send_whatsapp(sender, "Prontinho, comecei do zero 💬 Me conta a situação do novo cliente.")
            return jsonify(status="ok"), 200

        # Primeiro: é um comando de empreendimento?
        resposta_comando = tratar_comando(sender, text)
        if resposta_comando is not None:
            send_whatsapp(sender, resposta_comando)
            return jsonify(status="ok"), 200

        # Senão: conversa normal com a Riqueza
        answer = ask_riqueza(sender, text)
        send_whatsapp(sender, answer)
    except Exception:
        log.exception("Erro processando webhook")
    return jsonify(status="ok"), 200


@app.get("/")
def health():
    return "Riqueza no ar ✅", 200


# Inicializa o banco ao subir o app
try:
    init_db()
    log.info("Banco inicializado.")
except Exception:
    log.exception("Falha ao inicializar o banco (verifique DATABASE_URL)")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
