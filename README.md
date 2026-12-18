# Riqueza — Assistente de Vendas (TOM Paraíso)

Bot de WhatsApp onde a **Sarah descreve a situação de um cliente** e recebe de volta a **mensagem pronta** pra enviar + o próximo passo, no jeito dela. Roda em Python (Flask) + Claude API + WhatsApp Cloud API, deploy no Railway.

> A Sarah é a **única usuária**. Ela conversa com a Riqueza num chat privado do WhatsApp; a Riqueza não fala com os clientes — ela prepara as respostas pra Sarah copiar e colar.

---

## Como a sua mãe vai usar (o fluxo)

1. A Riqueza tem **um número de WhatsApp próprio** (o número do WhatsApp Cloud API).
2. Sua mãe salva esse número nos contatos como **"Riqueza"**.
3. Ela abre o chat da Riqueza e **descreve a situação**, ex:
   > *"Cliente Claudia, do TOM. Mandei as plantas, ela sumiu faz 3 dias."*
4. A Riqueza responde na hora com a **mensagem pronta** + próximo passo.
5. Sua mãe **copia a mensagem** e cola no chat real do cliente.
6. Pra começar outro cliente do zero, ela digita **`novo`**.

Como sua mãe sempre inicia a conversa, o bot vive dentro da "janela de 24h" do WhatsApp — então **não precisa de mensagem-modelo aprovada** pra responder. Simples.

---

## Arquitetura

```
Mãe (WhatsApp)  ──▶  Webhook Meta  ──▶  Railway (Flask)  ──▶  Claude API (system = cerebro.md)
      ▲                                                              │
      └──────────────  resposta da Riqueza  ◀───────────────────────────┘
```

---

## Passo a passo do WhatsApp Cloud API (Meta)

Tudo de graça no plano de teste — perfeito pra 1 usuária.

1. Acesse **developers.facebook.com** → *My Apps* → **Create App** → tipo **Business**.
2. No app, adicione o produto **WhatsApp**.
3. Em *WhatsApp → API Setup* você já ganha:
   - um **número de teste** (o número da Riqueza),
   - o **Phone number ID** → vai em `WHATSAPP_PHONE_NUMBER_ID`,
   - um **token temporário (24h)** → serve pra testar hoje.
4. Ainda em *API Setup*, no campo **"To"**, adicione o **número da sua mãe** como destinatário permitido (o número de teste pode falar com até 5 números verificados — e você só precisa de 1). Ela recebe um código de confirmação no WhatsApp.
5. **Token que não expira (importante pro sábado!):** o token de 24h morre no meio do lançamento. Gere um **permanente**:
   - *business.facebook.com* → **Business Settings → Users → System Users** → crie um System User (role Admin) → **Generate token** → escolha o app → permissões `whatsapp_business_messaging` e `whatsapp_business_management` → copie o token → vai em `WHATSAPP_TOKEN`.

## Deploy no Railway

1. Suba esta pasta pro GitHub.
2. No Railway: **New Project → Deploy from GitHub repo** → selecione o repo.
3. Em **Variables**, crie as variáveis do `.env.example` (com os valores reais).
4. O Railway te dá uma **URL pública** (ex: `https://seu-app.up.railway.app`). Confira que abre e mostra "Riqueza (assistente TOM) no ar ✅".

## Conectar o webhook

1. No app da Meta: *WhatsApp → Configuration → Webhook* → **Edit**.
2. **Callback URL:** `https://seu-app.up.railway.app/webhook`
3. **Verify token:** o mesmo texto que você pôs em `WHATSAPP_VERIFY_TOKEN`.
4. Salve (a Meta chama o `GET /webhook` e valida).
5. Em **Webhook fields**, clique em **Subscribe** no campo **`messages`**.

Pronto. Peça pra sua mãe mandar um "oi" no chat da Riqueza — deve responder.

---

## Rodar local (opcional, pra testar antes)

```bash
pip install -r requirements.txt
cp .env.example .env      # preencha os valores
# exporte as variáveis do .env e rode:
python app.py
```
Pra expor o webhook local pra Meta, use um túnel (ex: `ngrok http 8080`) e aponte a Callback URL pra URL do ngrok + `/webhook`.

---

## Estrutura

| Arquivo | O quê |
|---|---|
| `app.py` | Webhook + chamada à Claude + envio no WhatsApp |
| `cerebro.md` | **O cérebro da Riqueza** (voz, método de venda, produto TOM). Edite aqui pra ensinar coisas novas — sem mexer no código. |
| `requirements.txt` | Dependências |
| `Procfile` | Comando de start no Railway (gunicorn) |
| `.env.example` | Modelo das variáveis de ambiente |

## Comandos que a sua mãe pode digitar

- Qualquer descrição de situação → resposta pronta.
- **`novo`** (ou `limpar`) → esquece o cliente anterior e começa do zero.

## Próximos passos (depois do lançamento)

- Plugar **preços/faixas** e a **regra de renda do HIS/HMP** no `cerebro.md`.
- Adicionar outros empreendimentos (Green View etc.).
- Persistir o histórico (hoje é em memória e zera se o Railway reiniciar).
