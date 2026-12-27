"""
Boteco — cardápio simples com Pix direto e cartão (Mercado Pago).

Feito para barzinho/boteco de dono que hoje só aceita Pix passando a chave:
- Cliente monta o pedido, faz registro básico (nome + telefone/WhatsApp).
- Pix: gera copia e cola + QR Code (BR Code) com o valor certinho, direto
  na chave do dono, sem taxa. O dono confere no banco dele e confirma na
  tela dele (Pix direto NÃO confirma sozinho).
- Cartão: Checkout Pro do Mercado Pago, com a taxa da operadora INCLUÍDA
  no valor que o cliente paga (gross-up), para o dono receber o valor do
  pedido. A taxa é configurável no painel e mostrada ao cliente antes.
  Sem credencial configurada, cartão fica indisponível e o Pix funciona.
- Bebida alcoólica exige confirmação +18.
- Tela do dono (/dono) protegida por senha do dono, criada no primeiro
  acesso e guardada só com hash seguro. Cardápio do cliente fica aberto.

- Com MONGO_URI válido no .env: MongoDB (produtos, pedidos, config, clientes).
- Sem MONGO_URI: MODO DEMONSTRAÇÃO — produtos/pedidos em memória, mas o
  registro do dono (senha) e o cadastro da empresa/config ficam guardados
  em arquivo local (dados-locais.json, ao lado do app), pra reiniciar o
  processo não voltar pro primeiro acesso. No Render o disco é
  temporário: produção lá continua precisando do MONGO_URI.
"""
import base64
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import (Flask, Response, jsonify, make_response, redirect,
                   render_template, request)

load_dotenv()

app = Flask(__name__)
# Nota de entrada (XML/PDF) do dono: arquivo de até 5 MB (conferido na
# rota, com erro claro). O teto geral fica um pouco acima disso.
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

MONGO_URI = os.environ.get("MONGO_URI", "").strip()
MONGO_DB = os.environ.get("MONGO_DB", "boteco").strip() or "boteco"
# Sem MongoDB (ou com o Mongo fora do ar na subida): o registro do dono
# e o cadastro da empresa/config NÃO podem ficar só na memória, senão
# todo reinício do processo volta pra tela de criar registro. Eles vão
# pra este arquivo local (escrita atômica, permissão só do dono do
# processo). Com MongoDB conectado, o banco manda e o arquivo é
# ignorado — nunca apaga nem sobrescreve o que está no banco.
ARQUIVO_DADOS_LOCAIS = (
    os.environ.get("DADOS_LOCAIS_ARQUIVO", "").strip()
    or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "dados-locais.json"))

CATEGORIAS = ["Cervejas", "Refrigerantes", "Doses", "Porções",
              "Petiscos", "Sem Álcool"]
STATUS_VALIDOS = ["aguardando_pix", "aguardando_cartao", "pago",
                  "preparando", "entregue", "cancelado"]

# NCM automático de bebida (tabela conferida em beevix.com.br/ncm/produto/bebidas).
# Só entra código confirmado nessa fonte. Gin, licor, energético, copão/drink
# misto, gelo, cigarro, petisco e suco de fruta NÃO têm automático: campo
# manual. Produto já cadastrado não é alterado na listagem — o NCM só
# preenche no cadastro novo ou na próxima edição.
def _texto_sem_acento(texto):
    texto = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in texto if not unicodedata.combining(c))


def _volume_acima_de_2l(nome_norm):
    for valor, unidade in re.findall(
            r"(\d+(?:[.,]\d+)?)\s*(ml|litros?|l)\b", nome_norm):
        numero = float(valor.replace(",", "."))
        if unidade == "ml":
            numero /= 1000
        if numero > 2:
            return True
    return False


def ncm_automatico(nome, categoria=""):
    """NCM da bebida pelo nome/categoria, ou '' sem automático (manual)."""
    n = _texto_sem_acento(nome)
    cat = _texto_sem_acento(categoria)
    # Sem automático confirmado: nunca chutar código pra estes.
    if re.search(r"\b(suco|energetico|energy drink|gin|licor|copao|drink|"
                 r"caipirinha|gelo|cigarro|champanha|champagne)\b", n):
        return ""
    if re.search(r"\b(cerveja|chopp)\b", n) and re.search(
            r"sem alcool|zero alcool|0[.,]0", n):
        return "2202.91.00"  # cerveja sem álcool
    if re.search(r"\bespumante\b", n):
        return "2204.10.90"  # espumante (não champanha)
    if re.search(r"\bvinho\b", n):
        return "" if _volume_acima_de_2l(n) else "2204.21.00"  # até 2 L
    if re.search(r"\b(cachaca|rum)\b", n):
        return "2208.40.00"
    if re.search(r"\b(vodca|vodka)\b", n):
        return "2208.60.00"
    if re.search(r"\b(uisque|whisky|whiskey)\b", n):
        return "" if _volume_acima_de_2l(n) else "2208.30.20"  # até 2 L
    if re.search(r"agua tonica|agua saborizada|\btonica\b", n):
        return "2202.10.00"
    if re.search(r"\b(refrigerante|refri|coca-cola|coca cola|fanta|sprite|"
                 r"pepsi|soda limonada)\b", n) or "guarana antarctica" in n:
        return "2202.10.00"
    if re.search(r"agua mineral|agua gaseificada|agua com gas|"
                 r"agua sem gas", n) or re.fullmatch(
            r"\s*agua(\s+\d+\s*(ml|l|litros?))?\s*", n):
        return "2201.10.00"  # sem açúcar/aroma
    if re.search(r"\b(cerveja|chopp)\b", n):
        return "2203.00.00"  # cerveja de malte
    if re.search(r"bebida (nao alcoolica|sem alcool)", n):
        return "2202.99.00"  # outras bebidas não alcoólicas
    # Pela categoria (marca sem a palavra da bebida no nome).
    if cat == "cervejas":
        return "2202.91.00" if re.search(
            r"sem alcool|zero alcool", n) else "2203.00.00"
    if cat == "refrigerantes":
        return "2202.10.00"
    if cat == "sem alcool" and n.strip():
        return "2202.99.00"
    return ""


def normalizar_ncm(valor):
    """'' se vazio; 'XXXX.XX.XX' se 8 dígitos; None se formato inválido."""
    texto = str(valor or "").strip()
    if not texto:
        return ""
    digitos = re.sub(r"[.\s]", "", texto)
    if not re.fullmatch(r"\d{8}", digitos):
        return None
    return f"{digitos[:4]}.{digitos[4:6]}.{digitos[6:]}"


def agora():
    return datetime.now(timezone.utc).isoformat()


def parse_valor(valor):
    if valor is None or valor == "":
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip().replace("R$", "").replace(" ", "")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    return float(texto)


def parse_bool(valor, padrao=False):
    if valor is None:
        return padrao
    if isinstance(valor, bool):
        return valor
    return str(valor).strip().lower() in ("1", "true", "sim", "on", "ativo")


def erro(msg, status=400):
    return jsonify({"ok": False, "erro": msg}), status


def dinheiro(valor):
    return round(float(valor) + 1e-9, 2)


CODIGO_ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem I, L, O, 0, 1


def gerar_codigo_confirmacao():
    """Código curto e único do pedido, para conferir no balcão (anti-calote)."""
    while True:
        codigo = "".join(secrets.choice(CODIGO_ALFABETO) for _ in range(6))
        if not any(p.get("codigo_confirmacao") == codigo
                   for p in store.listar_pedidos(limite=1000)):
            return codigo


def garantir_codigo(pedido):
    if pedido and not pedido.get("codigo_confirmacao"):
        pedido["codigo_confirmacao"] = gerar_codigo_confirmacao()
        store.salvar_pedido(pedido)
    return pedido


def _data_local(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")) \
            .astimezone(ZoneInfo("America/Sao_Paulo")).date()
    except Exception:
        return None


def resumo_do_dia(pedidos):
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    pagos = [p for p in pedidos
             if p.get("status") in ("pago", "preparando", "entregue")
             and (p.get("pagamento") or {}).get("status") == "confirmado"
             and _data_local((p.get("pagamento") or {}).get("confirmado_em")
                             or p.get("criado_em")) == hoje]
    return {
        "total_recebido_hoje": dinheiro(sum(float(p.get("total") or 0)
                                            for p in pagos)),
        "pedidos_pagos_hoje": len(pagos),
        "aguardando": sum(1 for p in pedidos
                          if str(p.get("status", "")).startswith("aguardando")),
    }


# --------------------------------------------------------------------------
# Configuração padrão (tudo editável no painel do dono)
# --------------------------------------------------------------------------
CONFIG_PADRAO = {
    "nome_boteco": "Bar do Zé",
    "slogan": "Cerveja gelada, porção caprichada e Pix sem complicação",
    "whatsapp": "",
    # Cadastro da empresa: fica no PRIMEIRO ACESSO, na mesma tela em
    # que o dono cria a senha dele (não nos Ajustes). A consulta de
    # CNPJ na ReceitaWS só PREENCHE estes campos; o que o dono
    # corrigir na mão é o que fica salvo, e só salva quando ele
    # confirma criando a senha. Razão/fantasia/situação/regime/
    # atividade não viram campo visível duplicado: aparecem só no
    # resuminho discreto da tela inicial.
    "cnpj": "",                 # só os 14 dígitos
    "razao_social": "",
    "nome_fantasia": "",
    "endereco": "",
    "cep": "",
    "municipio": "",
    "uf": "",
    "email": "",
    "situacao_cadastral": "",
    "simples_optante": None,    # True/False, ou None = não consultado
    "simei_optante": None,      # True/False, ou None = não consultado
    "atividade_principal": "",
    "cnpj_ultima_atualizacao": "",
    # Pix direto na chave do dono
    "pix_chave": "",            # CPF, CNPJ, telefone, e-mail ou chave aleatória
    "pix_nome": "",             # nome do recebedor (como está no banco)
    "pix_cidade": "",           # cidade do recebedor
    # Cartão via Mercado Pago (taxa incluída para o cliente)
    "mp_ativo": False,
    "mp_access_token": "",
    "mp_public_key": "",
    "mp_url_publica": "",       # ex.: https://meuboteco.exemplo.com
    "mp_modo": "teste",         # teste | producao
    "cartao_credito_ativo": True,
    "cartao_debito_ativo": True,
    "parcelas_max": 12,
    # Taxas estimadas da operadora (%). Conferir na conta do Mercado Pago:
    # variam por parcela e prazo de recebimento.
    "taxa_debito_percent": 1.99,
    "taxa_credito_1x_percent": 4.99,
    "taxa_credito_parcela_extra_percent": 1.50,  # soma por parcela além da 1ª
    # Mesas e cartão de mesa para imprimir
    "quantidade_mesas": 10,
    "empresa_cartao_nome": "nossa empresa",
    "empresa_cartao_whatsapp": "27 99803-1796",
    # Foto de produto novo (nota de entrada) no Cloudinary, igual ao
    # padrão dos outros sistemas: só cloud name + preset UNSIGNED, que
    # sobe direto do navegador do dono. api_key/api_secret NUNCA entram
    # aqui nem na tela. Vazio = sem upload; dá pra pular a foto ou colar
    # o link da imagem na mão. Também aceita as variáveis de ambiente
    # CLOUDINARY_CLOUD_NAME / CLOUDINARY_UPLOAD_PRESET no servidor.
    "cloudinary_cloud_name": "",
    "cloudinary_upload_preset": "",
}

# Presets de embalagem de bar (editáveis por produto no painel).
# A quantidade por caixa VARIA por marca/embalagem: confira na caixa que
# o fornecedor entrega e ajuste no produto se for diferente.
PRESETS_EMBALAGEM = [
    {"chave": "lata", "rotulo": "Lata — caixa com 12", "unidades_por_caixa": 12},
    {"chave": "long_neck", "rotulo": "Long neck — caixa com 24", "unidades_por_caixa": 24},
    {"chave": "garrafa_600", "rotulo": "Garrafa 600 ml — engradado com 24", "unidades_por_caixa": 24},
    {"chave": "litrao", "rotulo": "Litrão — caixa com 12", "unidades_por_caixa": 12},
    {"chave": "refri_2l", "rotulo": "Refrigerante 2 L — fardo com 6", "unidades_por_caixa": 6},
    {"chave": "refri_lata", "rotulo": "Lata de refrigerante — caixa com 12", "unidades_por_caixa": 12},
    {"chave": "unidade", "rotulo": "Unidade avulsa (sem caixa)", "unidades_por_caixa": 1},
]

# nome, categoria, preço, descrição, alcoólico, imagem,
# estoque inicial, unidades por caixa, embalagem, controlar estoque
PRODUTOS_EXEMPLO = [
    ("Brahma Lata 350ml", "Cervejas", 6.00, "Trincando de gelada", True, "cerveja-brahma-lata.jpg", 48, 12, "Lata — caixa com 12", True),
    ("Skol Lata 350ml", "Cervejas", 6.00, "Desce redondo", True, "cerveja-skol-lata.jpg", 48, 12, "Lata — caixa com 12", True),
    ("Antarctica Garrafa 600ml", "Cervejas", 14.00, "Pra dividir na mesa", True, "cerveja-antarctica-600.jpg", 24, 24, "Garrafa 600 ml — engradado com 24", True),
    ("Original Garrafa 600ml", "Cervejas", 15.00, "Antarctica Original, bem gelada", True, "cerveja-original-600.jpg", 24, 24, "Garrafa 600 ml — engradado com 24", True),
    ("Heineken Long Neck 330ml", "Cervejas", 11.00, "Puro malte, geladinha", True, "cerveja-heineken-ln.jpg", 24, 24, "Long neck — caixa com 24", True),
    ("Budweiser Long Neck 330ml", "Cervejas", 10.00, "Gelada, direto do freezer", True, "cerveja-budweiser-ln.jpg", 24, 24, "Long neck — caixa com 24", True),
    ("Stella Artois Long Neck 330ml", "Cervejas", 11.00, "Premium, bem gelada", True, "cerveja-stella-ln.jpg", 24, 24, "Long neck — caixa com 24", True),
    ("Chopp 300ml", "Cervejas", 10.00, "Colarinho caprichado", True, "chopp.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Coca-Cola Lata 350ml", "Refrigerantes", 6.00, "Geladinha", False, "coca-lata.jpg", 36, 12, "Lata de refrigerante — caixa com 12", True),
    ("Guaraná Antarctica Lata 350ml", "Refrigerantes", 6.00, "Original do Brasil", False, "guarana-lata.jpg", 36, 12, "Lata de refrigerante — caixa com 12", True),
    ("Fanta Laranja Lata 350ml", "Refrigerantes", 6.00, "Sabor laranja", False, "fanta-lata.jpg", 24, 12, "Lata de refrigerante — caixa com 12", True),
    ("Sprite Lata 350ml", "Refrigerantes", 6.00, "Limão, refrescante", False, "sprite-lata.jpg", 24, 12, "Lata de refrigerante — caixa com 12", True),
    ("Pepsi Lata 350ml", "Refrigerantes", 6.00, "Geladinha", False, "pepsi-lata.jpg", 24, 12, "Lata de refrigerante — caixa com 12", True),
    ("Coca-Cola 2 Litros", "Refrigerantes", 14.00, "Pra mesa toda", False, "coca-2l.jpg", 12, 6, "Refrigerante 2 L — fardo com 6", True),
    ("Guaraná Antarctica 2 Litros", "Refrigerantes", 12.00, "Pra mesa toda", False, "guarana-2l.jpg", 12, 6, "Refrigerante 2 L — fardo com 6", True),
    ("Cachaça Dose 50ml", "Doses", 8.00, "Da boa, artesanal", True, "cachaca.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Caipirinha", "Doses", 18.00, "Limão, açúcar e cachaça", True, "caipirinha.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Whisky Dose", "Doses", 22.00, "Dose generosa", True, "whisky.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Batata Frita", "Porções", 28.00, "Crocante, com cheddar", False, "batata.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Calabresa Acebolada", "Porções", 34.00, "Com pãozinho pra acompanhar", False, "calabresa.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Frango a Passarinho", "Porções", 38.00, "Alho e limão", False, "frango.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Torresmo", "Petiscos", 24.00, "Pururuca crocante", False, "torresmo.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Amendoim Torrado", "Petiscos", 10.00, "Pra beliscar", False, "amendoim.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Pastelzinho (6 un.)", "Petiscos", 22.00, "Carne ou queijo", False, "pastel.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Suco Natural 400ml", "Sem Álcool", 10.00, "Laranja, limão ou maracujá", False, "suco.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
    ("Água Mineral 500ml", "Sem Álcool", 4.00, "Com ou sem gás", False, "agua.jpg", 24, 12, "Lata — caixa com 12", True),
    ("Água de Coco", "Sem Álcool", 8.00, "Geladinha", False, "coco.jpg", 0, 1, "Unidade avulsa (sem caixa)", False),
]


def _chave_seed(nome):
    texto = unicodedata.normalize("NFKD", str(nome).lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", texto).strip("-")


def produtos_semente():
    return [{
        "id": uuid.uuid4().hex[:12], "nome": nome, "categoria": cat,
        "preco": preco, "descricao": desc, "alcoolico": alcool,
        "imagem": f"/static/img/{img}", "ativo": True, "ordem": i,
        "estoque": estoque, "estoque_minimo": 6,
        # 0 = meta automática (mínimo + 1 caixa) na lista de compra.
        "estoque_meta": 0,
        "fornecedor": ("Distribuidora de bebidas"
                       if cat in ("Cervejas", "Refrigerantes") else ""),
        "fornecedor_whatsapp": "",
        "unidades_por_caixa": por_caixa, "embalagem": embalagem,
        "controlar_estoque": controlar,
        "seed_chave": _chave_seed(nome),
        "criado_em": agora(),
    } for i, (nome, cat, preco, desc, alcool, img, estoque, por_caixa,
              embalagem, controlar) in enumerate(PRODUTOS_EXEMPLO)]


def normalizar_produto(produto):
    """Produtos antigos ganham os campos de estoque sem perder nada."""
    p = dict(produto)
    p.setdefault("estoque", 0)
    p.setdefault("estoque_minimo", 6)
    p.setdefault("estoque_meta", 0)
    p.setdefault("fornecedor", "")
    p.setdefault("fornecedor_whatsapp", "")
    p.setdefault("unidades_por_caixa", 1)
    p.setdefault("embalagem", "Unidade avulsa (sem caixa)")
    p.setdefault("controlar_estoque", False)
    # Nota de entrada: código do fornecedor, EAN e custo de compra.
    # Produto antigo ganha vazio/0 sem perder nada. Custo é dado do
    # dono: nunca vai pro cardápio do cliente (ver visao_produto_publica).
    p["codigo"] = str(p.get("codigo") or "").strip()[:40]
    p["ean"] = re.sub(r"\D", "", str(p.get("ean") or ""))[:14]
    try:
        p["custo"] = max(0.0, float(p.get("custo") or 0))
    except (TypeError, ValueError):
        p["custo"] = 0.0
    # NCM: produto antigo fica vazio aqui (não alterar já cadastrado);
    # preenche só no cadastro novo ou na próxima edição.
    p["ncm"] = str(p.get("ncm") or "").strip()
    try:
        p["estoque"] = int(p["estoque"])
    except (TypeError, ValueError):
        p["estoque"] = 0
    try:
        p["estoque_minimo"] = max(0, int(p["estoque_minimo"]))
    except (TypeError, ValueError):
        p["estoque_minimo"] = 6
    try:
        p["estoque_meta"] = max(0, int(p["estoque_meta"]))
    except (TypeError, ValueError):
        p["estoque_meta"] = 0
    p["fornecedor"] = str(p.get("fornecedor") or "").strip()[:80]
    p["fornecedor_whatsapp"] = re.sub(
        r"\D", "", str(p.get("fornecedor_whatsapp") or ""))[:13]
    try:
        p["unidades_por_caixa"] = max(1, int(p["unidades_por_caixa"]))
    except (TypeError, ValueError):
        p["unidades_por_caixa"] = 1
    p["controlar_estoque"] = parse_bool(p["controlar_estoque"])
    return p


# --------------------------------------------------------------------------
# Camada de dados: MongoDB ou memória (demonstração)
# --------------------------------------------------------------------------
class Store:
    def __init__(self):
        self.modo = "demonstracao"
        self.db = None
        self.erro_mongo = None
        self._produtos = []
        self._pedidos = []
        self._clientes = []
        self._compras_estoque = {}
        self._config = None
        self._auth = None
        self._local_lock = threading.Lock()
        self._local_mtime = None
        self.erro_local = None
        self._push_assinaturas = []
        self._contador = 0
        if MONGO_URI:
            try:
                from pymongo import MongoClient
                client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2500)
                client.admin.command("ping")
                self.db = client[MONGO_DB]
                self.modo = "mongodb"
                self.db.produtos.create_index("categoria")
                self.db.pedidos.create_index("criado_em")
                self.db.pedidos.create_index("status")
                self.db.clientes.create_index("telefone", unique=True)
                self.db.compras_estoque.create_index("chave", unique=True)
                self.db.push_assinaturas.create_index("endpoint",
                                                      unique=True)
            except Exception as exc:  # sobe em demonstração, sem travar
                self.erro_mongo = str(exc)
                self.db = None
        if self.db is None:
            # Registro do dono + empresa/config salvos antes (arquivo
            # local): existe dono -> tela de login, não criar registro.
            self._carregar_local(inicial=True)
        existentes = self.listar_produtos()
        if not existentes:
            for p in produtos_semente():
                self.salvar_produto(p)
        elif self.db is not None and not self.db.config.find_one(
                {"_id": "seed_marcas_v2"}):
            # Atualização ÚNICA sem apagar o que o dono já mexeu: entram só
            # as marcas novas que faltam. O marcador impede que produto
            # excluído pelo dono volte depois.
            chaves = {p.get("seed_chave") or _chave_seed(p.get("nome", ""))
                      for p in existentes}
            proxima_ordem = max((p.get("ordem", 0) for p in existentes),
                                default=-1) + 1
            for p in produtos_semente():
                if p["seed_chave"] not in chaves:
                    p["ordem"] = proxima_ordem
                    proxima_ordem += 1
                    self.salvar_produto(p)
            self.db.config.update_one(
                {"_id": "seed_marcas_v2"},
                {"$set": {"aplicado_em": agora()}}, upsert=True)

    # produtos -------------------------------------------------------------
    def listar_produtos(self):
        if self.db is not None:
            docs = list(self.db.produtos.find({}, {"_id": 0}).sort("ordem", 1))
            return [normalizar_produto(p) for p in docs]
        return [normalizar_produto(p) for p in
                sorted(self._produtos, key=lambda p: p.get("ordem", 0))]

    def obter_produto(self, pid):
        return next((p for p in self.listar_produtos() if p["id"] == pid), None)

    def salvar_produto(self, produto):
        if self.db is not None:
            self.db.produtos.update_one({"id": produto["id"]},
                                        {"$set": produto}, upsert=True)
        else:
            self._produtos = [p for p in self._produtos
                              if p["id"] != produto["id"]] + [produto]
        return produto

    def excluir_produto(self, pid):
        if self.db is not None:
            return self.db.produtos.delete_one({"id": pid}).deleted_count > 0
        antes = len(self._produtos)
        self._produtos = [p for p in self._produtos if p["id"] != pid]
        return len(self._produtos) < antes

    # entrada da lista de compra (idempotente: apertar 2x não duplica) -----
    def registrar_compra_estoque(self, chave, registro):
        """True se registrou agora; False se essa chave já tinha entrado."""
        if self.db is not None:
            try:
                self.db.compras_estoque.insert_one(
                    {"chave": chave, **registro})
                return True
            except Exception as exc:
                if exc.__class__.__name__ == "DuplicateKeyError":
                    return False
                raise
        if chave in self._compras_estoque:
            return False
        self._compras_estoque[chave] = registro
        return True

    def obter_compra_estoque(self, chave):
        """Compra já registrada com essa chave (nota duplicada) ou None."""
        if self.db is not None:
            return self.db.compras_estoque.find_one(
                {"chave": chave}, {"_id": 0})
        registro = self._compras_estoque.get(chave)
        return {"chave": chave, **registro} if registro else None

    def listar_compras_estoque(self, limite=20):
        """Últimas entradas guardadas (lista de compra e notas), novas 1º."""
        if self.db is not None:
            return list(self.db.compras_estoque.find({}, {"_id": 0})
                        .sort("criado_em", -1).limit(limite))
        registros = [{"chave": chave, **registro}
                     for chave, registro in self._compras_estoque.items()]
        return sorted(registros, key=lambda r: r.get("criado_em") or "",
                      reverse=True)[:limite]

    # pedidos --------------------------------------------------------------
    def proximo_numero(self):
        if self.db is not None:
            doc = self.db.contadores.find_one_and_update(
                {"_id": "pedido"}, {"$inc": {"n": 1}}, upsert=True,
                return_document=True)
            return int(doc["n"])
        self._contador += 1
        return self._contador

    def salvar_pedido(self, pedido):
        if self.db is not None:
            self.db.pedidos.update_one({"id": pedido["id"]},
                                       {"$set": pedido}, upsert=True)
        else:
            self._pedidos = [p for p in self._pedidos
                             if p["id"] != pedido["id"]] + [pedido]
        return pedido

    def obter_pedido(self, pid):
        if self.db is not None:
            return self.db.pedidos.find_one({"id": pid}, {"_id": 0})
        return next((p for p in self._pedidos if p["id"] == pid), None)

    def listar_pedidos(self, limite=200):
        if self.db is not None:
            return list(self.db.pedidos.find({}, {"_id": 0})
                        .sort("criado_em", -1).limit(limite))
        return sorted(self._pedidos, key=lambda p: p["criado_em"],
                      reverse=True)[:limite]

    # clientes básicos -------------------------------------------------------
    def registrar_cliente(self, nome, telefone):
        cliente = {"nome": nome, "telefone": telefone,
                   "atualizado_em": agora()}
        if self.db is not None:
            self.db.clientes.update_one(
                {"telefone": telefone},
                {"$set": cliente, "$setOnInsert": {"criado_em": agora(),
                                                    "id": uuid.uuid4().hex[:12]}},
                upsert=True)
            return self.db.clientes.find_one({"telefone": telefone}, {"_id": 0})
        existente = next((c for c in self._clientes
                          if c["telefone"] == telefone), None)
        if existente:
            existente.update(cliente)
            return existente
        cliente.update({"id": uuid.uuid4().hex[:12], "criado_em": agora()})
        self._clientes.append(cliente)
        return cliente

    # registro local (sem MongoDB): dono + empresa/config em arquivo ----
    def _carregar_local(self, inicial=False):
        """Lê dados-locais.json pra memória. Arquivo ausente = vazio
        (primeiro acesso de verdade). Arquivo ilegível NUNCA é apagado:
        na subida ele é guardado ao lado com sufixo .corrompido-<hora>
        e o erro fica registrado; numa releitura, vale o que já estava
        na memória."""
        with self._local_lock:
            try:
                mtime = os.stat(ARQUIVO_DADOS_LOCAIS).st_mtime_ns
            except OSError:
                return
            try:
                with open(ARQUIVO_DADOS_LOCAIS, encoding="utf-8") as arq:
                    dados = json.load(arq)
                if not isinstance(dados, dict):
                    raise ValueError("formato inesperado")
            except Exception as exc:
                self.erro_local = f"arquivo local ilegível: {exc}"
                self._local_mtime = mtime
                if inicial:
                    try:
                        os.replace(
                            ARQUIVO_DADOS_LOCAIS,
                            f"{ARQUIVO_DADOS_LOCAIS}.corrompido-"
                            f"{int(time.time())}")
                        self._local_mtime = None
                    except OSError:
                        pass
                return
            config = dados.get("config")
            auth = dados.get("auth")
            self._config = config if isinstance(config, dict) else None
            self._auth = auth if isinstance(auth, dict) else None
            self._local_mtime = mtime
            self.erro_local = None

    def _recarregar_local_se_mudou(self):
        # Outro processo/worker pode ter criado o registro depois que
        # este subiu: recarregar a página tem que enxergar o dono que
        # já existe, não voltar pra tela de criar registro.
        if self.db is not None:
            return
        try:
            mtime = os.stat(ARQUIVO_DADOS_LOCAIS).st_mtime_ns
        except OSError:
            return
        if mtime != self._local_mtime:
            self._carregar_local()

    def _persistir_local(self):
        """Grava dono + config no arquivo local (atômico: escreve ao
        lado e troca). Falha não derruba o fluxo, mas fica registrada
        em erro_local pra tela/API avisarem em vez de fingir que
        guardou."""
        with self._local_lock:
            temporario = (f"{ARQUIVO_DADOS_LOCAIS}.tmp-"
                          f"{os.getpid()}-{threading.get_ident()}")
            try:
                with open(temporario, "w", encoding="utf-8") as arq:
                    json.dump({"config": self._config, "auth": self._auth},
                              arq, ensure_ascii=False)
                    arq.flush()
                    os.fsync(arq.fileno())
                try:
                    os.chmod(temporario, 0o600)
                except OSError:
                    pass
                os.replace(temporario, ARQUIVO_DADOS_LOCAIS)
                self._local_mtime = os.stat(
                    ARQUIVO_DADOS_LOCAIS).st_mtime_ns
                self.erro_local = None
                return True
            except Exception as exc:
                self.erro_local = f"não consegui gravar o arquivo local: {exc}"
                try:
                    os.remove(temporario)
                except OSError:
                    pass
                return False

    # config -----------------------------------------------------------------
    def obter_config(self):
        cfg = dict(CONFIG_PADRAO)
        salva = None
        if self.db is not None:
            salva = self.db.config.find_one({"_id": "geral"}, {"_id": 0})
        else:
            self._recarregar_local_se_mudou()
            salva = self._config
        if salva:
            cfg.update({k: v for k, v in salva.items() if k in CONFIG_PADRAO})
        return cfg

    def salvar_config(self, cfg):
        limpa = {k: cfg.get(k, CONFIG_PADRAO[k]) for k in CONFIG_PADRAO}
        limpa["atualizado_em"] = agora()
        if self.db is not None:
            self.db.config.update_one({"_id": "geral"}, {"$set": limpa},
                                      upsert=True)
        else:
            self._config = limpa
            self._persistir_local()
        return self.obter_config()

    # senha/sessões do dono (documento separado, fora da config geral) ----
    def obter_auth(self):
        if self.db is not None:
            doc = self.db.config.find_one({"_id": "auth_dono"}, {"_id": 0})
            return doc or {}
        self._recarregar_local_se_mudou()
        return dict(self._auth or {})

    def salvar_auth(self, auth):
        if self.db is not None:
            self.db.config.update_one({"_id": "auth_dono"},
                                      {"$set": auth}, upsert=True)
        else:
            self._auth = dict(auth)
            self._persistir_local()
        return self.obter_auth()

    # assinaturas de notificação push do dono (uma por aparelho) --------
    def salvar_push_assinatura(self, assinatura):
        if self.db is not None:
            self.db.push_assinaturas.update_one(
                {"endpoint": assinatura["endpoint"]},
                {"$set": assinatura}, upsert=True)
        else:
            self._push_assinaturas = [
                a for a in self._push_assinaturas
                if a["endpoint"] != assinatura["endpoint"]] + [assinatura]
        return assinatura

    def listar_push_assinaturas(self):
        if self.db is not None:
            return list(self.db.push_assinaturas.find({}, {"_id": 0}))
        return [dict(a) for a in self._push_assinaturas]

    def remover_push_assinatura(self, endpoint):
        if self.db is not None:
            return self.db.push_assinaturas.delete_one(
                {"endpoint": endpoint}).deleted_count > 0
        antes = len(self._push_assinaturas)
        self._push_assinaturas = [
            a for a in self._push_assinaturas
            if a["endpoint"] != endpoint]
        return len(self._push_assinaturas) < antes


store = Store()


# --------------------------------------------------------------------------
# Login do dono: senha com hash seguro + sessão no aparelho (cookie)
# --------------------------------------------------------------------------
# A senha NUNCA fica em texto puro: guarda só o hash PBKDF2 com sal.
# A sessão é um código aleatório no cookie do aparelho; no banco fica só
# o hash desse código, com validade. Esqueci a senha: defina a variável
# de ambiente DONO_SENHA_REDEFINIR com uma senha nova e reinicie o
# serviço — ela vira a senha do dono e derruba as sessões abertas.
# Depois de entrar, troque a senha nos Ajustes e APAGUE a variável.
SENHA_DONO_MIN = 6
SESSAO_DONO_DIAS = 30
COOKIE_DONO = "boteco_dono"
_tentativas_login = {}  # ip -> [epoch das falhas recentes]
_login_lock = threading.Lock()


def _hash_senha(senha):
    sal = secrets.token_bytes(16)
    iteracoes = 200_000
    derivado = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, iteracoes)
    return "pbkdf2${}${}${}".format(
        iteracoes, base64.b64encode(sal).decode(),
        base64.b64encode(derivado).decode())


def _conferir_senha(senha, guardado):
    try:
        _, iteracoes, sal_b64, hash_b64 = str(guardado).split("$")
        derivado = hashlib.pbkdf2_hmac(
            "sha256", str(senha).encode(),
            base64.b64decode(sal_b64), int(iteracoes))
        return hmac.compare_digest(base64.b64encode(derivado).decode(),
                                   hash_b64)
    except Exception:
        return False


def tem_senha_dono():
    return bool((store.obter_auth() or {}).get("senha_hash"))


def _hash_token_sessao(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def _sessoes_vivas(auth):
    limite = time.time()
    return {h: exp for h, exp in (auth.get("sessoes") or {}).items()
            if float(exp or 0) > limite}


def definir_senha_dono(senha, manter_token=None):
    """Grava a senha (só o hash) e derruba as outras sessões abertas."""
    auth = store.obter_auth()
    auth["senha_hash"] = _hash_senha(senha)
    auth["senha_atualizada_em"] = agora()
    sessoes = _sessoes_vivas(auth)
    if manter_token:
        manter = _hash_token_sessao(manter_token)
        sessoes = {h: e for h, e in sessoes.items() if h == manter}
    else:
        sessoes = {}
    auth["sessoes"] = sessoes
    store.salvar_auth(auth)


def criar_sessao_dono():
    token = secrets.token_urlsafe(32)
    auth = store.obter_auth()
    sessoes = _sessoes_vivas(auth)
    sessoes[_hash_token_sessao(token)] = (
        time.time() + SESSAO_DONO_DIAS * 24 * 3600)
    auth["sessoes"] = sessoes
    store.salvar_auth(auth)
    return token


def sessao_dono_valida():
    token = request.cookies.get(COOKIE_DONO) or ""
    if not token or not tem_senha_dono():
        return False
    auth = store.obter_auth()
    expira = _sessoes_vivas(auth).get(_hash_token_sessao(token))
    return bool(expira)


def encerrar_sessao_dono():
    token = request.cookies.get(COOKIE_DONO) or ""
    if token:
        auth = store.obter_auth()
        sessoes = _sessoes_vivas(auth)
        sessoes.pop(_hash_token_sessao(token), None)
        auth["sessoes"] = sessoes
        store.salvar_auth(auth)


def _resposta_com_cookie_sessao(resposta, token):
    seguro = bool(request.is_secure or request.headers.get(
        "X-Forwarded-Proto", "").lower() == "https")
    resposta.set_cookie(COOKIE_DONO, token,
                        max_age=SESSAO_DONO_DIAS * 24 * 3600,
                        httponly=True, samesite="Lax", secure=seguro,
                        path="/")
    return resposta


def _validar_nova_senha(senha, confirmar):
    senha = str(senha or "")
    if len(senha) < SENHA_DONO_MIN:
        return (f"A senha precisa ter pelo menos {SENHA_DONO_MIN} "
                "caracteres.")
    if confirmar is not None and senha != str(confirmar or ""):
        return "A confirmação não bate com a senha. Digite de novo."
    return None


# Recuperação de senha esquecida (ver README): variável de ambiente.
_senha_redefinir = os.environ.get("DONO_SENHA_REDEFINIR", "").strip()
if len(_senha_redefinir) >= SENHA_DONO_MIN:
    definir_senha_dono(_senha_redefinir)
    print("Senha do dono redefinida pela variável DONO_SENHA_REDEFINIR. "
          "Entre, troque a senha nos Ajustes e apague a variável.")


@app.before_request
def proteger_tela_do_dono():
    """Tudo do dono exige login; cardápio/pagamento do cliente, não.

    /dono e /admin mostram a tela de login (ou criar senha no primeiro
    acesso). APIs do dono sem sessão respondem 401 sem vazar nada.
    Páginas de impressão do dono voltam para a tela de login.
    """
    caminho = request.path
    if caminho in ("/api/dono/sessao", "/api/dono/login",
                   "/api/dono/criar-senha", "/api/dono/logout",
                   "/api/dono/cnpj/consultar"):
        # A consulta de CNPJ fica fora daqui porque ela acontece no
        # primeiro acesso, ANTES de existir senha/sessão. Quem barra
        # depois que a senha já existe é a própria rota: com senha
        # criada, ela exige sessão do dono (ver api_dono_consultar_cnpj).
        return None
    if caminho.startswith("/api/dono/"):
        if not sessao_dono_valida():
            return jsonify({"ok": False, "login_necessario": True,
                            "erro": "Faça login na tela do dono."}), 401
        return None
    if caminho.startswith("/dono/"):
        if not sessao_dono_valida():
            return redirect("/dono")
    return None


# --------------------------------------------------------------------------
# Presença das mesas: quem leu o QR e está com o cardápio aberto
# --------------------------------------------------------------------------
# Presença é efêmera de propósito: fica na memória do processo, sem
# localização e sem dado pessoal — só mesa + sessão do aparelho. O
# cardápio manda um sinal (heartbeat) a cada poucos segundos; sem sinal
# por PRESENCA_EXPIRA_SEGUNDOS, a mesa volta a ficar inativa sozinha.
PRESENCA_EXPIRA_SEGUNDOS = 180
_presencas_mesa = {}       # sessao -> {mesa, numero, entrou_em, ultimo_sinal}
_ultima_entrada_mesa = {}  # "Mesa 1" -> epoch da última entrada
_presenca_lock = threading.Lock()


def numero_da_mesa(valor):
    """'Mesa 4', 'mesa4' ou '4' -> 4. Sem número, None."""
    achado = re.search(r"\d{1,3}", str(valor or ""))
    if not achado:
        return None
    numero = int(achado.group())
    return numero if 1 <= numero <= 999 else None


def normalizar_mesa(valor):
    numero = numero_da_mesa(valor)
    if numero:
        return f"Mesa {numero}"
    texto = re.sub(r"[^A-Za-z0-9 ]", "", str(valor or "")).strip()[:20]
    return texto


def _iso_de_epoch(epoch):
    if not epoch:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _limpar_presencas(agora_epoch=None):
    agora_epoch = agora_epoch or time.time()
    expiradas = [s for s, p in _presencas_mesa.items()
                 if agora_epoch - p["ultimo_sinal"] > PRESENCA_EXPIRA_SEGUNDOS]
    for sessao in expiradas:
        del _presencas_mesa[sessao]
    return agora_epoch


def registrar_presenca_mesa(mesa, sessao):
    mesa = normalizar_mesa(mesa)
    sessao = re.sub(r"[^A-Za-z0-9_-]", "", str(sessao or ""))[:80]
    if not mesa or not sessao:
        return None
    agora_epoch = time.time()
    with _presenca_lock:
        _limpar_presencas(agora_epoch)
        atual = _presencas_mesa.get(sessao)
        if not atual or atual["mesa"] != mesa:
            _presencas_mesa[sessao] = {
                "mesa": mesa, "numero": numero_da_mesa(mesa),
                "entrou_em": agora_epoch, "ultimo_sinal": agora_epoch,
            }
            _ultima_entrada_mesa[mesa] = agora_epoch
        else:
            atual["ultimo_sinal"] = agora_epoch
        conectados = sum(1 for p in _presencas_mesa.values()
                         if p["mesa"] == mesa)
    return {"mesa": mesa, "conectados": conectados,
            "expira_em_segundos": PRESENCA_EXPIRA_SEGUNDOS}


def visao_mesas(cfg, pedidos=None):
    """Mesas cadastradas + qualquer mesa ativa/com pedido, pro painel."""
    agora_epoch = time.time()
    with _presenca_lock:
        _limpar_presencas(agora_epoch)
        presencas = [dict(p) for p in _presencas_mesa.values()]
        ultimas = dict(_ultima_entrada_mesa)
    try:
        quantidade = max(1, min(100, int(cfg.get("quantidade_mesas") or 10)))
    except (TypeError, ValueError):
        quantidade = 10
    numeros = set(range(1, quantidade + 1))
    for p in presencas:
        if p.get("numero"):
            numeros.add(p["numero"])
    pedidos = pedidos if pedidos is not None else store.listar_pedidos(limite=1000)
    pedidos_por_mesa = {}
    for pedido in pedidos:
        mesa = normalizar_mesa(pedido.get("mesa"))
        if not mesa:
            continue
        numero = numero_da_mesa(mesa)
        if numero:
            numeros.add(numero)
        pedidos_por_mesa.setdefault(mesa, []).append(pedido)
    mesas = []
    for numero in sorted(numeros):
        mesa = f"Mesa {numero}"
        da_mesa = [p for p in presencas if p["mesa"] == mesa]
        pedidos_mesa = pedidos_por_mesa.get(mesa, [])
        aguardando = [p for p in pedidos_mesa
                      if str(p.get("status", "")).startswith("aguardando")]
        pagos_abertos = [p for p in pedidos_mesa
                         if p.get("status") in ("pago", "preparando")]
        ultimo_pedido = pedidos_mesa[0] if pedidos_mesa else None
        desde = min((p["entrou_em"] for p in da_mesa), default=None)
        mesas.append({
            "mesa": mesa,
            "numero": numero,
            "ativa": bool(da_mesa),
            "conectados": len(da_mesa),
            "ativa_desde": _iso_de_epoch(desde),
            "ativa_ha_segundos": int(agora_epoch - desde) if desde else None,
            "ultima_entrada": _iso_de_epoch(ultimas.get(mesa)),
            "ultimo_sinal": _iso_de_epoch(
                max((p["ultimo_sinal"] for p in da_mesa), default=None)),
            "pedidos_aguardando": len(aguardando),
            "pedidos_pagos_abertos": len(pagos_abertos),
            "ultimo_pedido": ({
                "numero": ultimo_pedido.get("numero"),
                "status": ultimo_pedido.get("status"),
                "total": ultimo_pedido.get("total"),
                "criado_em": ultimo_pedido.get("criado_em"),
                "cliente": (ultimo_pedido.get("cliente") or {}).get("nome"),
            } if ultimo_pedido else None),
        })
    return mesas


# --------------------------------------------------------------------------
# Pix BR Code (copia e cola) — padrão Banco Central, com CRC16
# --------------------------------------------------------------------------
def _sem_acento(texto, limite):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^A-Za-z0-9 ]", "", texto).strip().upper()
    return (texto or "RECEBEDOR")[:limite]


def _tlv(campo, valor):
    return f"{campo}{len(valor):02d}{valor}"


def _crc16(payload):
    crc = 0xFFFF
    for byte in payload.encode("utf-8"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return f"{crc:04X}"


def gerar_pix_copia_e_cola(chave, nome, cidade, valor, txid):
    """BR Code Pix estático com valor. txid: só letras/números, até 25."""
    chave = str(chave).strip()
    txid = re.sub(r"[^A-Za-z0-9]", "", str(txid or ""))[:25] or "PEDIDO"
    conta = _tlv("00", "br.gov.bcb.pix") + _tlv("01", chave)
    payload = (
        _tlv("00", "01")
        + _tlv("26", conta)
        + _tlv("52", "0000")
        + _tlv("53", "986")
        + _tlv("54", f"{float(valor):.2f}")
        + _tlv("58", "BR")
        + _tlv("59", _sem_acento(nome, 25))
        + _tlv("60", _sem_acento(cidade, 15))
        + _tlv("62", _tlv("05", txid))
        + "6304"
    )
    return payload + _crc16(payload)


def _qr_png(texto):
    """PNG do QR Code. Requer pacote qrcode (requirements.txt)."""
    import qrcode
    img = qrcode.make(texto, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --------------------------------------------------------------------------
# Taxa do cartão incluída (gross-up): cliente paga a taxa, dono recebe cheio
# --------------------------------------------------------------------------
def taxa_cartao_percent(cfg, forma, parcelas=1):
    if forma == "cartao_debito":
        return float(cfg.get("taxa_debito_percent") or 0)
    base = float(cfg.get("taxa_credito_1x_percent") or 0)
    extra = float(cfg.get("taxa_credito_parcela_extra_percent") or 0)
    return base + extra * max(0, int(parcelas or 1) - 1)


def total_com_taxa(valor_pedido, taxa_percent):
    """Valor que o cliente paga para o dono receber valor_pedido após a taxa.

    total = pedido / (1 - taxa/100), arredondado para cima no centavo,
    para nunca faltar para o dono."""
    taxa = float(taxa_percent or 0)
    if taxa <= 0:
        return dinheiro(valor_pedido)
    if taxa >= 100:
        raise ValueError("Taxa do cartão inválida (100% ou mais).")
    bruto = float(valor_pedido) / (1 - taxa / 100.0)
    return math.ceil(bruto * 100 - 1e-9) / 100.0


def _mp_configurado(cfg):
    return bool(cfg.get("mp_ativo")
                and (cfg.get("mp_access_token") or "").strip())


def _mascarar(token):
    token = (token or "").strip()
    if not token:
        return ""
    return "••••" + token[-4:] if len(token) > 4 else "••••"


def cloudinary_config(cfg=None):
    """Cloudinary da foto de produto: cloud name + preset UNSIGNED.

    Vale o que o dono salvou nos Ajustes; se estiver vazio, vale a
    variável de ambiente do servidor (mesmo nome usado nos outros
    sistemas). Nunca envolve api_key/api_secret.
    """
    cfg = cfg if cfg is not None else store.obter_config()
    cloud = (str(cfg.get("cloudinary_cloud_name") or "").strip()
             or os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip())
    preset = (str(cfg.get("cloudinary_upload_preset") or "").strip()
              or os.environ.get("CLOUDINARY_UPLOAD_PRESET", "").strip())
    valido = bool(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cloud or "")
                  and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", preset or ""))
    return {"cloud_name": cloud if valido else "",
            "upload_preset": preset if valido else "",
            "configurado": valido}


def visao_config_dono(cfg):
    """Painel do dono: token nunca volta inteiro, só mascarado."""
    v = {k: cfg.get(k) for k in CONFIG_PADRAO if k != "mp_access_token"}
    v["mp_access_token_mascarado"] = _mascarar(cfg.get("mp_access_token"))
    v["mp_tem_token"] = bool((cfg.get("mp_access_token") or "").strip())
    v["mp_configurado"] = _mp_configurado(cfg)
    v["pix_configurado"] = bool((cfg.get("pix_chave") or "").strip())
    v["cloudinary"] = cloudinary_config(cfg)
    return v


def visao_config_publica(cfg):
    """Cardápio do cliente: sem chave Pix completa nem token."""
    return {
        "nome_boteco": cfg.get("nome_boteco"),
        "slogan": cfg.get("slogan"),
        "whatsapp": cfg.get("whatsapp"),
        "pix_disponivel": bool((cfg.get("pix_chave") or "").strip()),
        "cartao_disponivel": _mp_configurado(cfg),
        "cartao_credito_ativo": bool(cfg.get("cartao_credito_ativo")),
        "cartao_debito_ativo": bool(cfg.get("cartao_debito_ativo")),
        "parcelas_max": int(cfg.get("parcelas_max") or 12),
        "taxa_debito_percent": float(cfg.get("taxa_debito_percent") or 0),
        "taxa_credito_1x_percent": float(cfg.get("taxa_credito_1x_percent") or 0),
        "taxa_credito_parcela_extra_percent": float(
            cfg.get("taxa_credito_parcela_extra_percent") or 0),
    }


# --------------------------------------------------------------------------
# Mercado Pago — Checkout Pro (só cartão; Pix é direto na chave do dono)
# --------------------------------------------------------------------------
MP_API = "https://api.mercadopago.com"


def _mp_http(metodo, caminho, token, corpo=None):
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        MP_API + caminho, data=dados, method=metodo,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode() or "{}")
        except Exception:
            return exc.code, {}


def _telefone_partes(telefone):
    digitos = re.sub(r"\D", "", str(telefone or ""))
    if digitos.startswith("55") and len(digitos) > 11:
        digitos = digitos[2:]
    if len(digitos) >= 10:
        return digitos[:2], digitos[2:]
    return "", digitos


def montar_preferencia_mp(pedido, cfg, base_url):
    """Checkout com o total JÁ com a taxa incluída e dados do cliente."""
    forma = pedido["pagamento"]["forma"]
    parcelas = int(pedido["pagamento"].get("parcelas") or 1)
    total = float(pedido["pagamento"]["total_cliente"])
    excluidos = [{"id": "bank_transfer"}, {"id": "ticket"}]  # sem Pix/boleto aqui
    if forma == "cartao_credito":
        excluidos.append({"id": "debit_card"})
    else:
        excluidos.append({"id": "credit_card"})
    area, numero = _telefone_partes(pedido["cliente"]["telefone"])
    nome = pedido["cliente"]["nome"].strip()
    partes = nome.split(" ", 1)
    base = (cfg.get("mp_url_publica") or base_url or "").rstrip("/")
    pref = {
        "items": [{
            "title": f"Pedido #{pedido['numero']} — {cfg.get('nome_boteco')}"[:120],
            "quantity": 1, "unit_price": dinheiro(total),
            "currency_id": "BRL",
        }],
        "payer": {
            "name": partes[0],
            "surname": partes[1] if len(partes) > 1 else "",
            "phone": {"area_code": area, "number": numero},
        },
        "external_reference": str(pedido["id"]),
        "payment_methods": {
            "excluded_payment_types": excluidos,
            "installments": parcelas if forma == "cartao_credito" else 1,
            "default_installments": parcelas if forma == "cartao_credito" else 1,
        },
        "back_urls": {
            "success": f"{base}/pagamento/retorno/sucesso?pedido={pedido['id']}",
            "pending": f"{base}/pagamento/retorno/pendente?pedido={pedido['id']}",
            "failure": f"{base}/pagamento/retorno/falha?pedido={pedido['id']}",
        },
        "metadata": {"pedido_numero": pedido["numero"],
                     "valor_pedido_sem_taxa": pedido["total"]},
    }
    if base.startswith("https://"):
        pref["auto_return"] = "approved"
        pref["notification_url"] = f"{base}/webhook/mercadopago"
    return pref


def criar_checkout_mp(pedido, cfg, base_url):
    status, resp = _mp_http("POST", "/checkout/preferences",
                            cfg["mp_access_token"].strip(),
                            montar_preferencia_mp(pedido, cfg, base_url))
    init_point = resp.get("init_point") or resp.get("sandbox_init_point")
    if status not in (200, 201) or not init_point:
        raise RuntimeError(
            "O Mercado Pago recusou a criação do checkout "
            f"(HTTP {status}). Confira o Access Token no painel.")
    return init_point, resp.get("id")



# --------------------------------------------------------------------------
# Estoque do bar: unidades, entrada por caixa/engradado, baixa na venda
# --------------------------------------------------------------------------
def estoque_disponivel(produto, pedidos=None):
    """Unidades livres pra vender: estoque menos o reservado em pedidos
    ainda aguardando pagamento. None = produto sem controle de estoque."""
    produto = normalizar_produto(produto)
    if not produto["controlar_estoque"]:
        return None
    if pedidos is None:
        pedidos = store.listar_pedidos(limite=1000)
    reservado = 0
    for pedido in pedidos:
        if str(pedido.get("status", "")).startswith("aguardando"):
            for item in pedido.get("itens") or []:
                if item.get("produto_id") == produto["id"]:
                    reservado += int(item.get("quantidade") or 0)
    return produto["estoque"] - reservado


def visao_produto_publica(produto, pedidos=None):
    p = normalizar_produto(produto)
    # Custo de compra é só do dono: fora do cardápio do cliente. A aba
    # Estoque do dono recoloca custo/código/EAN na resposta dela.
    p.pop("custo", None)
    disponivel = estoque_disponivel(p, pedidos)
    p["estoque_disponivel"] = disponivel
    p["esgotado"] = disponivel is not None and disponivel <= 0
    p["ultimas_unidades"] = bool(
        disponivel is not None and 0 < disponivel <= p["estoque_minimo"])
    return p


def baixar_estoque_pedido(pedido):
    """Baixa uma vez só, quando o pagamento é confirmado."""
    if pedido.get("estoque_baixado"):
        return
    for item in pedido.get("itens") or []:
        produto = store.obter_produto(str(item.get("produto_id") or ""))
        if produto and normalizar_produto(produto)["controlar_estoque"]:
            produto = normalizar_produto(produto)
            produto["estoque"] -= int(item.get("quantidade") or 0)
            store.salvar_produto(produto)
    pedido["estoque_baixado"] = True
    pedido["estoque_devolvido"] = False


def devolver_estoque_pedido(pedido):
    """Cancelou depois de pago e antes de entregar: volta pro estoque."""
    if not pedido.get("estoque_baixado") or pedido.get("estoque_devolvido"):
        return
    for item in pedido.get("itens") or []:
        produto = store.obter_produto(str(item.get("produto_id") or ""))
        if produto and normalizar_produto(produto)["controlar_estoque"]:
            produto = normalizar_produto(produto)
            produto["estoque"] += int(item.get("quantidade") or 0)
            store.salvar_produto(produto)
    pedido["estoque_devolvido"] = True



# --------------------------------------------------------------------------
# Notificações push (Web Push) pro dono: pedido novo e pagamento aprovado
# --------------------------------------------------------------------------
# Chaves VAPID SÓ por variável de ambiente (Render > Environment):
# VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY e VAPID_SUBJECT (ex.: mailto:...).
# Nunca no código, no zip nem na tela. Sem as três, nada quebra: o botão
# no painel avisa que falta configurar e nenhum envio é tentado.
def _vapid_env():
    valores = {
        "VAPID_PUBLIC_KEY": os.environ.get("VAPID_PUBLIC_KEY", "").strip(),
        "VAPID_PRIVATE_KEY": os.environ.get("VAPID_PRIVATE_KEY", "").strip(),
        "VAPID_SUBJECT": os.environ.get("VAPID_SUBJECT", "").strip(),
    }
    faltando = [nome for nome, valor in valores.items() if not valor]
    return {**valores, "faltando": faltando,
            "configurado": not faltando}


def _brl(valor):
    return "R$ " + f"{float(valor or 0):.2f}".replace(".", ",")


def _local_do_pedido(pedido):
    if pedido.get("mesa"):
        return str(pedido["mesa"])
    entrega = pedido.get("entrega") or pedido.get("tipo_entrega")
    if entrega:
        return f"Entrega: {entrega}" if entrega is not True else "Entrega"
    return "Balcão"


def _enviar_webpush(assinatura, payload, vapid):
    """Envio de verdade (pywebpush). Separado pra teste poder mockar."""
    from pywebpush import webpush
    return webpush(
        subscription_info={"endpoint": assinatura["endpoint"],
                           "keys": assinatura.get("keys") or {}},
        data=json.dumps(payload, ensure_ascii=False),
        vapid_private_key=vapid["VAPID_PRIVATE_KEY"],
        vapid_claims={"sub": vapid["VAPID_SUBJECT"]},
        ttl=3600, timeout=10)


def _status_http_erro(exc):
    resposta = getattr(exc, "response", None)
    status = getattr(resposta, "status_code", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def enviar_push_dono(titulo, corpo, url="/dono", tag=None):
    """Manda pros aparelhos do dono. Nunca levanta erro pro fluxo do
    pedido/pagamento; assinatura expirada (404/410) é apagada do banco."""
    vapid = _vapid_env()
    if not vapid["configurado"]:
        return {"ok": False, "enviados": 0, "removidas": 0,
                "erro": "Notificações push não configuradas no servidor: "
                        "faltam " + ", ".join(vapid["faltando"]) +
                        " no ambiente (Render > Environment)."}
    payload = {"title": titulo, "body": corpo, "url": url,
               "tag": tag or "bar-do-ze"}
    enviados, removidas, falhas = 0, 0, []
    for assinatura in store.listar_push_assinaturas():
        try:
            _enviar_webpush(assinatura, payload, vapid)
            enviados += 1
        except ImportError:
            return {"ok": False, "enviados": enviados,
                    "removidas": removidas,
                    "erro": "Biblioteca pywebpush não instalada no "
                            "servidor (pip install -r requirements.txt)."}
        except Exception as exc:  # um aparelho ruim não trava os outros
            if _status_http_erro(exc) in (404, 410):
                if store.remover_push_assinatura(assinatura["endpoint"]):
                    removidas += 1
            else:
                falhas.append(str(exc)[:200])
    resultado = {"ok": not falhas, "enviados": enviados,
                 "removidas": removidas}
    if falhas:
        resultado["erro"] = falhas[0]
    return resultado


def _notificar_push_async(funcao, pedido):
    """Push em segundo plano: pedido/pagamento não esperam o serviço
    de notificação responder (nem quebram se ele falhar)."""
    copia = json.loads(json.dumps(pedido, default=str))

    def _rodar():
        try:
            funcao(copia)
        except Exception as exc:
            print(f"Aviso push falhou (pedido segue normal): {exc}")

    threading.Thread(target=_rodar, daemon=True).start()


def notificar_pedido_novo(pedido):
    return enviar_push_dono(
        f"🍺 Pedido novo #{pedido.get('numero')}",
        f"{_local_do_pedido(pedido)} · {_brl(pedido.get('total'))} · "
        f"{(pedido.get('cliente') or {}).get('nome', 'Cliente')}",
        url="/dono", tag=f"pedido-{pedido.get('id')}")


def notificar_pagamento_aprovado(pedido):
    forma = (pedido.get("pagamento") or {}).get("forma")
    rotulo = "Pix" if forma == "pix" else "Cartão"
    return enviar_push_dono(
        f"✅ Pagamento aprovado #{pedido.get('numero')}",
        f"{_local_do_pedido(pedido)} · {_brl(pedido.get('total'))} · "
        f"{rotulo}",
        url="/dono", tag=f"pagamento-{pedido.get('id')}")


# --------------------------------------------------------------------------
# Rotas — telas
# --------------------------------------------------------------------------
@app.route("/")
def tela_cardapio():
    return render_template("cardapio.html", mesa_numero=None)


@app.route("/mesa/<int:numero>")
def tela_cardapio_mesa(numero):
    """Endereço permanente do QR da mesa: /mesa/1, /mesa/2... não expira."""
    if numero < 1 or numero > 999:
        return erro("Mesa inválida.", 404)
    return render_template("cardapio.html", mesa_numero=numero)


@app.route("/dono")
@app.route("/admin")
def tela_dono():
    if not sessao_dono_valida():
        cfg = store.obter_config()
        tem_senha = tem_senha_dono()
        # Cadastro da empresa só vai pra tela no primeiro acesso (sem
        # senha ainda). Com senha criada, a tela de login NÃO recebe
        # dado fiscal nenhum de quem não entrou.
        empresa = {} if tem_senha else {
            campo: cfg.get(campo) for campo in (
                "nome_boteco", "whatsapp", "cnpj", "razao_social",
                "nome_fantasia", "endereco", "cep", "municipio", "uf",
                "email", "situacao_cadastral", "simples_optante",
                "simei_optante", "atividade_principal",
                "cnpj_ultima_atualizacao")}
        resposta = make_response(render_template(
            "login_dono.html", tem_senha=tem_senha,
            nome_boteco=cfg.get("nome_boteco"), empresa=empresa,
            modo=store.modo, erro_mongo=bool(store.erro_mongo)))
    else:
        resposta = make_response(render_template("dono.html"))
    # Tela do dono nunca vem de cache do aparelho: recarregar depois
    # de criar o registro tem que mostrar o login/painel de agora,
    # não a tela de primeiro acesso guardada no navegador.
    resposta.headers["Cache-Control"] = "no-store"
    return resposta



@app.route("/manifest.webmanifest")
def manifest_pwa():
    """PWA mínimo do painel do dono (instalar na tela de início; no
    iPhone é o que libera a notificação push). Sem redesenhar nada."""
    nome = store.obter_config().get("nome_boteco") or "Bar do Zé"
    resposta = jsonify({
        "name": f"{nome} — Tela do Dono",
        "short_name": str(nome)[:24],
        "start_url": "/dono",
        "scope": "/",
        "display": "standalone",
        "background_color": "#171310",
        "theme_color": "#171310",
        "lang": "pt-BR",
        "icons": [
            {"src": "/static/img/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": "/static/img/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any maskable"},
        ],
    })
    resposta.mimetype = "application/manifest+json"
    return resposta


@app.route("/sw.js")
def service_worker():
    """Service worker na raiz (escopo /), servido do static/sw.js."""
    caminho = os.path.join(app.static_folder, "sw.js")
    with open(caminho, "rb") as arquivo:
        conteudo = arquivo.read()
    return Response(conteudo, mimetype="application/javascript",
                    headers={"Service-Worker-Allowed": "/",
                             "Cache-Control": "no-cache"})


@app.route("/api/dono/push")
def api_dono_push_status():
    vapid = _vapid_env()
    return jsonify({
        "ok": True,
        "configurado": vapid["configurado"],
        "faltando": vapid["faltando"],
        # Chave pública pode ir pra tela (é pública); a privada, nunca.
        "public_key": vapid["VAPID_PUBLIC_KEY"] if vapid["configurado"]
        else "",
        "assinaturas": len(store.listar_push_assinaturas()),
    })


@app.route("/api/dono/push/assinatura", methods=["POST", "DELETE"])
def api_dono_push_assinatura():
    dados = request.get_json(silent=True) or {}
    if request.method == "DELETE":
        endpoint = str(dados.get("endpoint") or "").strip()
        if not endpoint:
            return erro("Informe a assinatura deste aparelho.")
        removida = store.remover_push_assinatura(endpoint)
        return jsonify({"ok": True, "removida": removida,
                        "assinaturas":
                        len(store.listar_push_assinaturas())})
    vapid = _vapid_env()
    if not vapid["configurado"]:
        return erro("Notificações push ainda não configuradas no "
                    "servidor: faltam " + ", ".join(vapid["faltando"]) +
                    " no ambiente (Render > Environment). "
                    "Nada foi ativado.", 409)
    assinatura = dados.get("subscription") or dados
    endpoint = str(assinatura.get("endpoint") or "").strip()
    chaves = assinatura.get("keys") or {}
    p256dh = str(chaves.get("p256dh") or "").strip()
    auth = str(chaves.get("auth") or "").strip()
    if (not endpoint.startswith("https://") or len(endpoint) > 2000
            or not p256dh or not auth
            or len(p256dh) > 500 or len(auth) > 500):
        return erro("Assinatura de notificação inválida neste aparelho.")
    agora_txt = agora()
    existente = next((a for a in store.listar_push_assinaturas()
                      if a["endpoint"] == endpoint), None)
    store.salvar_push_assinatura({
        "id": (existente or {}).get("id") or uuid.uuid4().hex[:16],
        "dono": "dono",
        "loja": store.obter_config().get("nome_boteco") or "Bar do Zé",
        "endpoint": endpoint,
        "keys": {"p256dh": p256dh, "auth": auth},
        "aparelho": str(request.headers.get("User-Agent") or "")[:200],
        "criado_em": (existente or {}).get("criado_em") or agora_txt,
        "atualizado_em": agora_txt,
    })
    return jsonify({"ok": True,
                    "assinaturas": len(store.listar_push_assinaturas())})


@app.route("/api/dono/push/assinatura/remover", methods=["POST"])
def api_dono_push_remover():
    dados = request.get_json(silent=True) or {}
    endpoint = str(dados.get("endpoint") or "").strip()
    if not endpoint:
        return erro("Informe a assinatura deste aparelho.")
    removida = store.remover_push_assinatura(endpoint)
    return jsonify({"ok": True, "removida": removida,
                    "assinaturas": len(store.listar_push_assinaturas())})


@app.route("/api/dono/sessao")
def api_dono_sessao():
    return jsonify({"ok": True, "tem_senha": tem_senha_dono(),
                    "logado": sessao_dono_valida()})


def _aplicar_cadastro_empresa(cfg, empresa):
    """Cadastro da empresa do primeiro acesso -> config da loja.

    Devolve mensagem de erro ou None. Só mexe nos campos que vieram;
    sem o bloco "empresa" no pedido, a config fica como estava (dado
    já salvo nunca é apagado por salvar outra coisa). O manual manda:
    vale o que ficou na tela quando o dono confirmou.
    """
    if not isinstance(empresa, dict):
        return None
    if "cnpj" in empresa:
        cnpj = cnpj_digitos(empresa.get("cnpj"))
        if cnpj and not cnpj_valido(cnpj):
            return ("CNPJ inválido: confira os 14 números (com os "
                    "dígitos verificadores) ou apague o CNPJ pra criar "
                    "só a senha e preencher o cadastro na mão depois.")
        cfg["cnpj"] = cnpj
    for campo in ("whatsapp", "endereco", "municipio", "email",
                  "razao_social", "nome_fantasia", "cep",
                  "situacao_cadastral", "atividade_principal",
                  "cnpj_ultima_atualizacao"):
        if campo in empresa:
            cfg[campo] = str(empresa.get(campo) or "").strip()
    if "uf" in empresa:
        cfg["uf"] = str(empresa.get("uf") or "").strip().upper()[:2]
    nome = str(empresa.get("nome_boteco") or "").strip()
    if nome:  # nome vazio não apaga o nome que já estava
        cfg["nome_boteco"] = nome
    for campo in ("simples_optante", "simei_optante"):
        if campo in empresa:
            valor = empresa.get(campo)
            cfg[campo] = valor if isinstance(valor, bool) else None
    # Nome/cidade do Pix só preenchem se estiverem vazios, pra não
    # trocar o que o dono já ajustou (igual era na busca antiga).
    if cfg.get("razao_social") and not (cfg.get("pix_nome") or "").strip():
        cfg["pix_nome"] = cfg["razao_social"]
    if cfg.get("municipio") and not (cfg.get("pix_cidade") or "").strip():
        cfg["pix_cidade"] = cfg["municipio"]
    return None


@app.route("/api/dono/criar-senha", methods=["POST"])
def api_dono_criar_senha():
    """Primeiro acesso: cadastro da empresa + criar a senha e entrar.

    O cadastro (CNPJ/ReceitaWS ou na mão) só salva aqui, quando o
    dono confirma criando a senha — buscar o CNPJ antes não salva
    nada. Erro/limite da ReceitaWS não trava: sem buscar, ou com a
    busca falhando, ele cria a senha do mesmo jeito.
    """
    if tem_senha_dono():
        return erro("A senha do dono já foi criada. Faça login.", 409)
    dados = request.get_json(silent=True) or {}
    problema = _validar_nova_senha(dados.get("senha"),
                                   dados.get("confirmar"))
    if problema:
        return erro(problema)
    cfg = store.obter_config()
    problema = _aplicar_cadastro_empresa(cfg, dados.get("empresa"))
    if problema:
        return erro(problema)
    definir_senha_dono(str(dados["senha"]))
    if isinstance(dados.get("empresa"), dict):
        store.salvar_config(cfg)
    if not tem_senha_dono() or (store.db is None and store.erro_local):
        # Não fingir que registrou se não guardou: sem isso o dono
        # criava o registro e na próxima visita voltava tudo.
        return erro("Não consegui guardar o registro neste servidor "
                    f"({store.erro_local or 'leitura de volta falhou'}). "
                    "Confira o MONGO_URI ou a permissão de escrita da "
                    "pasta do sistema e tente de novo.", 500)
    token = criar_sessao_dono()
    resposta = make_response(jsonify(
        {"ok": True, "mensagem": "Senha criada! Bem-vindo, dono. 🍺"}))
    return _resposta_com_cookie_sessao(resposta, token)


@app.route("/api/dono/login", methods=["POST"])
def api_dono_login():
    if not tem_senha_dono():
        return erro("Ainda não há senha: crie a senha do dono primeiro.",
                    409)
    ip = request.remote_addr or "?"
    agora_epoch = time.time()
    with _login_lock:
        falhas = [t for t in _tentativas_login.get(ip, [])
                  if agora_epoch - t < 600]
        _tentativas_login[ip] = falhas
    if len(falhas) >= 10:
        return erro("Muitas tentativas erradas. Espere 10 minutos e "
                    "tente de novo.", 429)
    dados = request.get_json(silent=True) or {}
    guardado = (store.obter_auth() or {}).get("senha_hash")
    if not _conferir_senha(dados.get("senha") or "", guardado):
        with _login_lock:
            _tentativas_login.setdefault(ip, []).append(agora_epoch)
        return erro("Senha errada. Confira e tente de novo.", 401)
    with _login_lock:
        _tentativas_login.pop(ip, None)
    token = criar_sessao_dono()
    resposta = make_response(jsonify({"ok": True,
                                      "mensagem": "Login feito! 🍺"}))
    return _resposta_com_cookie_sessao(resposta, token)


@app.route("/api/dono/logout", methods=["POST"])
def api_dono_logout():
    encerrar_sessao_dono()
    resposta = make_response(jsonify({"ok": True,
                                      "mensagem": "Você saiu. Até logo!"}))
    resposta.delete_cookie(COOKIE_DONO, path="/")
    return resposta


@app.route("/api/dono/trocar-senha", methods=["POST"])
def api_dono_trocar_senha():
    # Exige sessão (before_request já barrou quem não está logado).
    dados = request.get_json(silent=True) or {}
    guardado = (store.obter_auth() or {}).get("senha_hash")
    if not _conferir_senha(dados.get("senha_atual") or "", guardado):
        return erro("A senha atual não bate. Confira e tente de novo.", 401)
    problema = _validar_nova_senha(dados.get("nova_senha"),
                                   dados.get("confirmar"))
    if problema:
        return erro(problema)
    definir_senha_dono(str(dados["nova_senha"]),
                       manter_token=request.cookies.get(COOKIE_DONO))
    return jsonify({"ok": True,
                    "mensagem": "Senha trocada! As outras sessões abertas "
                                "foram encerradas."})


@app.route("/pagamento/retorno/<resultado>")
def pagamento_retorno(resultado):
    if resultado not in ("sucesso", "pendente", "falha"):
        resultado = "pendente"
    pedido_id = (request.args.get("pedido")
                 or request.args.get("external_reference") or "")
    return render_template("retorno.html", resultado=resultado,
                           pedido_id=pedido_id,
                           nome_boteco=store.obter_config().get("nome_boteco"))


@app.route("/pedido/<pedido_id>")
def tela_sucesso_pedido(pedido_id):
    """Tela grande para o cliente apresentar ao dono no balcão."""
    return render_template("retorno.html", resultado="acompanhar",
                           pedido_id=pedido_id,
                           nome_boteco=store.obter_config().get("nome_boteco"))


@app.route("/api/status")
def api_status():
    cfg = store.obter_config()
    return jsonify({"ok": True, "modo": store.modo,
                    "nome_boteco": cfg.get("nome_boteco"),
                    "erro_mongo": store.erro_mongo,
                    "erro_local": store.erro_local})


@app.route("/api/cardapio")
def api_cardapio():
    cfg = store.obter_config()
    pedidos = store.listar_pedidos(limite=1000)
    produtos = [visao_produto_publica(p, pedidos)
                for p in store.listar_produtos() if p.get("ativo", True)]
    return jsonify({"ok": True, "config": visao_config_publica(cfg),
                    "categorias": CATEGORIAS, "produtos": produtos,
                    "modo": store.modo})


# --------------------------------------------------------------------------
# Rotas — pedido do cliente
# --------------------------------------------------------------------------
def _validar_cliente(dados):
    cliente = dados.get("cliente") or {}
    nome = str(cliente.get("nome") or "").strip()
    telefone = re.sub(r"\D", "", str(cliente.get("telefone") or ""))
    if len(nome) < 2:
        return None, "Informe seu nome para fazer o pedido."
    if len(telefone) < 10 or len(telefone) > 13:
        return None, "Informe um telefone/WhatsApp válido com DDD."
    return {"nome": nome, "telefone": telefone}, None


@app.route("/api/pedidos", methods=["POST"])
def api_criar_pedido():
    dados = request.get_json(silent=True) or {}
    cfg = store.obter_config()

    cliente, msg = _validar_cliente(dados)
    if msg:
        return erro(msg)

    itens_pedidos = dados.get("itens") or []
    if not itens_pedidos:
        return erro("Escolha pelo menos um item do cardápio.")
    itens, total, tem_alcool = [], 0.0, False
    pedidos_existentes = store.listar_pedidos(limite=1000)
    quantidades = {}
    for item in itens_pedidos:
        pid = str(item.get("produto_id") or "")
        quantidades[pid] = quantidades.get(pid, 0) + max(
            1, min(99, int(item.get("quantidade") or 1)))
    for item in itens_pedidos:
        produto = store.obter_produto(str(item.get("produto_id") or ""))
        if not produto or not produto.get("ativo", True):
            return erro("Um item do pedido não está mais no cardápio. "
                        "Atualize a página e tente de novo.")
        qtd = max(1, min(99, int(item.get("quantidade") or 1)))
        disponivel = estoque_disponivel(produto, pedidos_existentes)
        if disponivel is not None and quantidades[produto["id"]] > disponivel:
            if disponivel <= 0:
                return erro(f"{produto['nome']} esgotou. "
                            "Escolha outra bebida.", 409)
            return erro(f"Só restam {disponivel} unidade(s) de "
                        f"{produto['nome']}. Ajuste a quantidade.", 409)
        preco = dinheiro(produto["preco"])
        itens.append({"produto_id": produto["id"], "nome": produto["nome"],
                      "preco": preco, "quantidade": qtd,
                      "subtotal": dinheiro(preco * qtd),
                      "alcoolico": bool(produto.get("alcoolico"))})
        total += preco * qtd
        tem_alcool = tem_alcool or bool(produto.get("alcoolico"))
    total = dinheiro(total)

    if tem_alcool and not parse_bool(dados.get("maioridade_confirmada")):
        return erro("Pedido com bebida alcoólica: confirme que você tem "
                    "18 anos ou mais.", 403)

    forma = str(dados.get("pagamento") or "pix")
    if forma not in ("pix", "cartao_credito", "cartao_debito"):
        return erro("Forma de pagamento inválida.")
    parcelas = 1
    if forma == "cartao_credito":
        parcelas = max(1, min(int(cfg.get("parcelas_max") or 12),
                              int(dados.get("parcelas") or 1)))

    # Disponibilidade ANTES de criar o pedido (não quebra o Pix)
    if forma == "pix" and not (cfg.get("pix_chave") or "").strip():
        return erro("O Pix ainda não foi configurado pelo dono. "
                    "Chame no balcão.", 409)
    if forma != "pix":
        if not _mp_configurado(cfg):
            return erro("Pagamento no cartão indisponível no momento. "
                        "Você pode pagar no Pix, sem taxa.", 409)
        if forma == "cartao_credito" and not cfg.get("cartao_credito_ativo"):
            return erro("Cartão de crédito indisponível. Pague no Pix.", 409)
        if forma == "cartao_debito" and not cfg.get("cartao_debito_ativo"):
            return erro("Cartão de débito indisponível. Pague no Pix.", 409)

    taxa_percent = taxa_cartao_percent(cfg, forma, parcelas) \
        if forma != "pix" else 0.0
    try:
        total_cliente = total_com_taxa(total, taxa_percent)
    except ValueError as exc:
        return erro(str(exc))

    store.registrar_cliente(cliente["nome"], cliente["telefone"])
    pedido = {
        "id": uuid.uuid4().hex[:16],
        "numero": store.proximo_numero(),
        "codigo_confirmacao": gerar_codigo_confirmacao(),
        "cliente": cliente,
        "mesa": normalizar_mesa(dados.get("mesa")),
        "itens": itens,
        "total": total,  # valor que o dono recebe
        "pagamento": {
            "forma": forma, "parcelas": parcelas,
            "taxa_percent": taxa_percent,
            "taxa_valor": dinheiro(total_cliente - total),
            "total_cliente": total_cliente,
            "status": "aguardando",
        },
        "status": "aguardando_pix" if forma == "pix" else "aguardando_cartao",
        "maioridade_confirmada": tem_alcool,
        "criado_em": agora(), "atualizado_em": agora(),
    }

    resposta = {"ok": True, "pedido": pedido}
    if forma == "pix":
        copia_e_cola = gerar_pix_copia_e_cola(
            cfg["pix_chave"], cfg.get("pix_nome") or cfg.get("nome_boteco"),
            cfg.get("pix_cidade") or "BRASIL", total,
            f"BOTECO{pedido['numero']}")
        pedido["pagamento"]["pix_copia_e_cola"] = copia_e_cola
        resposta["pix"] = {
            "copia_e_cola": copia_e_cola, "valor": total,
            "qr_url": f"/api/pedidos/{pedido['id']}/pix-qr.png",
            "instrucao": "Pague no app do seu banco e mostre ao dono. "
                         "Ele confirma aqui na tela dele.",
        }
        store.salvar_pedido(pedido)
    else:
        store.salvar_pedido(pedido)
        try:
            checkout_url, pref_id = criar_checkout_mp(
                pedido, cfg, request.url_root)
        except Exception as exc:
            pedido["status"] = "cancelado"
            pedido["pagamento"]["status"] = "erro_checkout"
            pedido["atualizado_em"] = agora()
            store.salvar_pedido(pedido)
            return erro(str(exc) + " Você pode pagar no Pix, sem taxa.", 502)
        pedido["pagamento"]["preference_id"] = pref_id
        pedido["pagamento"]["checkout_url"] = checkout_url
        pedido["atualizado_em"] = agora()
        store.salvar_pedido(pedido)
        resposta["pedido"] = pedido
        resposta["checkout_url"] = checkout_url
    # Pedido gravado (Pix ou cartão): avisa o dono no aparelho dele.
    _notificar_push_async(notificar_pedido_novo, pedido)
    return jsonify(resposta), 201


@app.route("/api/pedidos/<pedido_id>", methods=["GET"])
def api_obter_pedido(pedido_id):
    pedido = garantir_codigo(store.obter_pedido(pedido_id))
    if not pedido:
        return erro("Pedido não encontrado.", 404)
    return jsonify({"ok": True, "pedido": pedido,
                    "nome_boteco": store.obter_config().get("nome_boteco")})


@app.route("/api/pedidos/<pedido_id>/pix-qr.png")
def api_pix_qr(pedido_id):
    pedido = store.obter_pedido(pedido_id)
    copia = ((pedido or {}).get("pagamento") or {}).get("pix_copia_e_cola")
    if not copia:
        return erro("QR do Pix não encontrado para este pedido.", 404)
    try:
        return Response(_qr_png(copia), mimetype="image/png")
    except ImportError:
        return erro("Pacote qrcode não instalado no servidor "
                    "(pip install -r requirements.txt). "
                    "Use o Pix copia e cola.", 501)


@app.route("/api/mesa/presenca", methods=["POST"])
def api_mesa_presenca():
    """Heartbeat do cardápio aberto numa mesa (sem dado pessoal)."""
    dados = request.get_json(silent=True) or {}
    presenca = registrar_presenca_mesa(dados.get("mesa"), dados.get("sessao"))
    if not presenca:
        return erro("Informe a mesa e a sessão do aparelho.")
    return jsonify({"ok": True, **presenca})


@app.route("/api/mesa-qr.png")
def api_mesa_qr():
    """QR permanente da mesa: aponta para /mesa/<número>, sem expirar."""
    mesa = normalizar_mesa(request.args.get("mesa", ""))
    numero = numero_da_mesa(mesa)
    base = (request.args.get("url") or request.url_root).rstrip("/")
    if numero:
        destino = f"{base}/mesa/{numero}"
    elif mesa:
        destino = base + "/?mesa=" + urllib.parse.quote(mesa)
    else:
        destino = base + "/"
    try:
        return Response(_qr_png(destino), mimetype="image/png")
    except ImportError:
        return erro("Pacote qrcode não instalado no servidor.", 501)


def _base_publica():
    cfg = store.obter_config()
    base = (request.args.get("url") or cfg.get("mp_url_publica")
            or request.url_root).rstrip("/")
    return base


def _cartao_mesa_dados(numeros):
    cfg = store.obter_config()
    base = _base_publica()
    whatsapp = str(cfg.get("empresa_cartao_whatsapp") or "").strip()
    digitos = re.sub(r"\D", "", whatsapp)
    if digitos and len(digitos) <= 11:
        digitos = "55" + digitos
    return {
        "nome_boteco": cfg.get("nome_boteco") or "Bar do Zé",
        "empresa": (cfg.get("empresa_cartao_nome") or "nossa empresa").strip(),
        "whatsapp": whatsapp,
        "whatsapp_link": f"https://wa.me/{digitos}" if digitos else "",
        "base": base,
        "mesas": [{"numero": n, "mesa": f"Mesa {n}",
                   "qr_url": "/api/mesa-qr.png?mesa=" + str(n)
                             + "&url=" + urllib.parse.quote(base, safe="")}
                  for n in numeros],
    }


# Cartão de mesa como IMAGEM pronta para papel foto (10x15 cm, 300 dpi).
# Desenhado no servidor com PIL: o dono baixa o PNG/JPG e imprime na
# gráfica, em papel foto ou onde quiser, sem depender da página do painel.
CARTAO_IMAGEM_LARGURA = 1181   # 10 cm a 300 dpi
CARTAO_IMAGEM_ALTURA = 1772    # 15 cm a 300 dpi
CARTAO_IMAGEM_DPI = 300


def _fonte_cartao(tamanho, negrito=True):
    from PIL import ImageFont
    nome = "DejaVuSans-Bold.ttf" if negrito else "DejaVuSans.ttf"
    caminho = os.path.join(app.root_path, "assets", "fonts", nome)
    return ImageFont.truetype(caminho, int(tamanho))


def _quebrar_texto(desenho, texto, fonte, largura_max, max_linhas=3):
    """Quebra o texto em linhas que cabem na largura, com reticências."""
    palavras = str(texto or "").split()
    if not palavras:
        return [""]
    linhas, atual = [], ""
    for palavra in palavras:
        tentativa = f"{atual} {palavra}".strip()
        if desenho.textlength(tentativa, font=fonte) <= largura_max:
            atual = tentativa
            continue
        if atual:
            linhas.append(atual)
        atual = palavra
        while desenho.textlength(atual, font=fonte) > largura_max \
                and len(atual) > 4:
            atual = atual[:-2].rstrip() + "…"
        if len(linhas) >= max_linhas:
            break
    if atual and len(linhas) < max_linhas:
        linhas.append(atual)
    elif atual and linhas:
        linhas[-1] = linhas[-1].rstrip("…") + "…"
    return linhas[:max_linhas]


def _texto_centralizado(desenho, centro_x, y, texto, tamanho, cor,
                        largura_max, negrito=True, max_linhas=2,
                        tamanho_minimo=28, espacamento=1.12, sombra=True):
    """Escreve texto centrado, diminuindo a fonte até caber. Devolve o y final."""
    tamanho = int(tamanho)
    while tamanho > tamanho_minimo:
        fonte = _fonte_cartao(tamanho, negrito)
        linhas = _quebrar_texto(desenho, texto, fonte, largura_max, max_linhas)
        completo = " ".join(linhas).replace("…", "").split() == \
            str(texto or "").split()
        if completo and len(linhas) <= max_linhas and all(
                desenho.textlength(linha, font=fonte) <= largura_max
                for linha in linhas):
            # Nome comprido que virou muitas linhas: prefere fonte menor.
            if max_linhas == 2 and len(linhas) == 2 and tamanho > 72 \
                    and len(str(texto).split()) <= 3:
                tamanho -= 8
                continue
            break
        tamanho -= 6
    fonte = _fonte_cartao(tamanho, negrito)
    linhas = _quebrar_texto(desenho, texto, fonte, largura_max, max_linhas)
    altura_linha = int(tamanho * espacamento)
    for linha in linhas:
        largura = desenho.textlength(linha, font=fonte)
        x = centro_x - largura / 2
        if sombra:
            desenho.text((x + 3, y + 4), linha, font=fonte, fill=(0, 0, 0))
        desenho.text((x, y), linha, font=fonte, fill=cor)
        y += altura_linha
    return y


def _qr_para_cartao(destino, tamanho_max=700):
    """QR nítido, com margem branca de leitura e módulos em escala inteira."""
    import qrcode
    from PIL import Image
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M,
                       border=4)
    qr.add_data(destino)
    qr.make(fit=True)
    modulos = qr.modules_count + 8  # inclui a margem branca (quiet zone)
    escala = max(1, tamanho_max // modulos)
    imagem = qr.make_image(fill_color="black", back_color="white") \
        .convert("RGB")
    return imagem.resize((modulos * escala, modulos * escala),
                         Image.NEAREST)


def _desenhar_caneca(desenho, centro_x, y):
    """Caneca de chopp simples, desenhada sem depender de emoji/fonte."""
    largura, altura = 92, 104
    x0, x1 = centro_x - largura // 2, centro_x + largura // 2
    # alça
    desenho.arc([x1 - 24, y + 30, x1 + 54, y + altura - 16],
                start=270, end=90, fill=(242, 193, 78), width=14)
    # corpo
    desenho.rounded_rectangle([x0, y + 24, x1, y + altura], radius=14,
                              fill=(217, 164, 65), outline=(255, 225, 150),
                              width=4)
    for deslocamento in (-26, 0, 26):
        desenho.line([centro_x + deslocamento, y + 42,
                      centro_x + deslocamento, y + altura - 16],
                     fill=(255, 226, 155), width=7)
    # espuma
    for cx, cy, raio in ((x0 + 8, y + 28, 24), (centro_x - 18, y + 16, 29),
                         (centro_x + 20, y + 15, 27), (x1 - 6, y + 29, 23)):
        desenho.ellipse([cx - raio, cy - raio, cx + raio, cy + raio],
                        fill=(255, 248, 225))
    return y + altura


def gerar_imagem_cartao_mesa(numero, cfg=None, base=None):
    """Imagem 1181x1772 do cartão da mesa, pronta para papel foto 10x15."""
    from PIL import Image, ImageDraw, ImageFilter

    cfg = cfg or store.obter_config()
    base = (base or _base_publica()).rstrip("/")
    destino = f"{base}/mesa/{numero}"
    largura, altura = CARTAO_IMAGEM_LARGURA, CARTAO_IMAGEM_ALTURA
    centro_x = largura // 2

    # Fundo de boteco desenhado: madeira escura, tábuas e luzes suaves.
    # (Não usa a foto-placeholder do chopp, que tem iniciais no meio.)
    cartao = Image.new("RGB", (largura, altura), (43, 27, 13))
    fundo = ImageDraw.Draw(cartao, "RGBA")
    for yy in range(altura):
        fracao = yy / max(1, altura - 1)
        vermelho = int(58 - 24 * fracao)
        verde = int(36 - 15 * fracao)
        azul = int(17 - 7 * fracao)
        fundo.line([(0, yy), (largura, yy)], fill=(vermelho, verde, azul))
    for yy in range(0, altura, 148):
        fundo.line([(0, yy), (largura, yy)], fill=(20, 11, 5, 150), width=5)
        fundo.line([(0, yy + 6), (largura, yy + 6)],
                   fill=(112, 72, 34, 90), width=2)
    luzes = Image.new("RGBA", (largura, altura), (0, 0, 0, 0))
    desenho_luzes = ImageDraw.Draw(luzes)
    for cx, cy, raio, alfa in ((130, 250, 150, 42), (1040, 390, 190, 36),
                               (90, 1120, 210, 30), (1085, 1390, 165, 40),
                               (250, 1640, 130, 30), (930, 90, 120, 34)):
        desenho_luzes.ellipse([cx - raio, cy - raio, cx + raio, cy + raio],
                              fill=(242, 193, 78, alfa))
    luzes = luzes.filter(ImageFilter.GaussianBlur(radius=46))
    cartao = Image.alpha_composite(cartao.convert("RGBA"), luzes).convert("RGB")

    desenho = ImageDraw.Draw(cartao, "RGBA")
    dourado = (242, 193, 78)
    creme = (245, 234, 217)
    desenho.rounded_rectangle([26, 26, largura - 27, altura - 27], radius=58,
                              outline=(217, 164, 65), width=11)
    desenho.rounded_rectangle([48, 48, largura - 49, altura - 49], radius=44,
                              outline=(242, 193, 78, 150), width=3)

    y = _desenhar_caneca(desenho, centro_x, 64) + 14
    nome_boteco = str(cfg.get("nome_boteco") or "Bar do Zé").strip()
    y = _texto_centralizado(desenho, centro_x, y, nome_boteco, 112, dourado,
                            largura - 170, max_linhas=2, tamanho_minimo=54)
    y += 16

    # Selo da mesa
    texto_mesa = f"Mesa {numero}"
    fonte_mesa = _fonte_cartao(82, True)
    largura_mesa = desenho.textlength(texto_mesa, font=fonte_mesa)
    selo_largura = int(largura_mesa + 150)
    selo_altura = 118
    desenho.rounded_rectangle(
        [centro_x - selo_largura // 2, y, centro_x + selo_largura // 2,
         y + selo_altura], radius=selo_altura // 2, fill=(217, 164, 65))
    desenho.text((centro_x - largura_mesa / 2, y + 14), texto_mesa,
                 font=fonte_mesa, fill=(36, 23, 8))
    y += selo_altura + 26

    y = _texto_centralizado(
        desenho, centro_x, y, "Aponte a câmera e peça pelo celular", 52,
        (255, 255, 255), largura - 190, max_linhas=2, tamanho_minimo=40)
    y += 22

    # QR grande sobre painel branco, com respiro para a câmera ler.
    # Reserva o rodapé: nome do bar em 2 linhas diminui o painel do QR,
    # nunca empurra o WhatsApp para fora do cartão.
    painel = max(560, min(740, altura - y - 382))
    painel_x = centro_x - painel // 2
    desenho.rounded_rectangle(
        [painel_x + 10, y + 14, painel_x + painel + 10, y + painel + 14],
        radius=46, fill=(0, 0, 0, 110))
    desenho.rounded_rectangle([painel_x, y, painel_x + painel, y + painel],
                              radius=46, fill=(255, 255, 255))
    qr = _qr_para_cartao(destino, tamanho_max=painel - 80)
    cartao.paste(qr, (centro_x - qr.width // 2, y + (painel - qr.height) // 2))
    desenho = ImageDraw.Draw(cartao, "RGBA")
    y += painel + 26

    y = _texto_centralizado(desenho, centro_x, y, "No Pix não tem taxa", 50,
                            (183, 244, 199), largura - 170, max_linhas=1)
    y += 22
    desenho.line([110, y, largura - 110, y], fill=(242, 193, 78), width=3)
    y += 24

    empresa = str(cfg.get("empresa_cartao_nome") or "nossa empresa").strip()
    whatsapp = str(cfg.get("empresa_cartao_whatsapp")
                   or "27 99803-1796").strip()
    y = _texto_centralizado(
        desenho, centro_x, y,
        f"Tenha seu cardápio digital com a {empresa}.", 40, creme,
        largura - 130, negrito=False, max_linhas=2, tamanho_minimo=32)
    y += 6
    _texto_centralizado(
        desenho, centro_x, y, f"Chame pelo WhatsApp: {whatsapp}", 46,
        (125, 216, 125), largura - 130, max_linhas=2, tamanho_minimo=34)
    return cartao


def _bytes_imagem_cartao(numero, formato, cfg=None, base=None):
    imagem = gerar_imagem_cartao_mesa(numero, cfg=cfg, base=base)
    buf = io.BytesIO()
    if formato == "jpg":
        imagem.save(buf, format="JPEG", quality=94, subsampling=1,
                    dpi=(CARTAO_IMAGEM_DPI, CARTAO_IMAGEM_DPI))
    else:
        imagem.save(buf, format="PNG", optimize=True,
                    dpi=(CARTAO_IMAGEM_DPI, CARTAO_IMAGEM_DPI))
    return buf.getvalue()


def _nome_arquivo_cartao(numero, formato, cfg=None):
    cfg = cfg or store.obter_config()
    nome = _chave_seed(cfg.get("nome_boteco") or "bar") or "bar"
    return f"{nome}-mesa-{numero}.{formato}"


def _resposta_imagem_cartao(numero, formato):
    if numero < 1 or numero > 999:
        return erro("Mesa inválida.", 404)
    cfg = store.obter_config()
    try:
        conteudo = _bytes_imagem_cartao(numero, formato, cfg=cfg)
    except ImportError:
        return erro("Pacotes Pillow/qrcode não instalados no servidor "
                    "(pip install -r requirements.txt).", 501)
    baixar = parse_bool(request.args.get("baixar"), padrao=True)
    disposicao = "attachment" if baixar else "inline"
    resposta = Response(
        conteudo,
        mimetype="image/jpeg" if formato == "jpg" else "image/png")
    resposta.headers["Content-Disposition"] = (
        f'{disposicao}; filename="{_nome_arquivo_cartao(numero, formato, cfg)}"')
    resposta.headers["Cache-Control"] = "private, no-store"
    return resposta


@app.route("/dono/mesa-cartao/<int:numero>/imagem.png")
def imagem_cartao_mesa_png(numero):
    """Imagem PNG do cartão (10x15 cm, 300 dpi), para papel foto."""
    return _resposta_imagem_cartao(numero, "png")


@app.route("/dono/mesa-cartao/<int:numero>/imagem.jpg")
def imagem_cartao_mesa_jpg(numero):
    """Imagem JPG do cartão (10x15 cm, 300 dpi), para papel foto."""
    return _resposta_imagem_cartao(numero, "jpg")


@app.route("/dono/mesas-cartoes/imagens.zip")
def imagens_cartoes_mesas_zip():
    """ZIP com uma imagem de cartão por mesa, pronta para imprimir."""
    cfg = store.obter_config()
    try:
        quantidade = int(request.args.get("quantidade")
                         or cfg.get("quantidade_mesas") or 10)
    except (TypeError, ValueError):
        quantidade = 10
    quantidade = max(1, min(100, quantidade))
    formato = str(request.args.get("formato") or "png").lower()
    if formato in ("jpeg", "jpg"):
        formato = "jpg"
    elif formato != "png":
        formato = "png"
    base = _base_publica()
    buf = io.BytesIO()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as pacote:
            for numero in range(1, quantidade + 1):
                pacote.writestr(
                    _nome_arquivo_cartao(numero, formato, cfg),
                    _bytes_imagem_cartao(numero, formato, cfg=cfg, base=base))
    except ImportError:
        return erro("Pacotes Pillow/qrcode não instalados no servidor "
                    "(pip install -r requirements.txt).", 501)
    nome_bar = _chave_seed(cfg.get("nome_boteco") or "bar") or "bar"
    resposta = Response(buf.getvalue(), mimetype="application/zip")
    resposta.headers["Content-Disposition"] = (
        f'attachment; filename="{nome_bar}-cartoes-mesas-{formato}.zip"')
    resposta.headers["Cache-Control"] = "private, no-store"
    return resposta


@app.route("/dono/mesa-cartao/<int:numero>")
def tela_cartao_mesa(numero):
    """Só o cartão personalizado da mesa — é isto que imprime, não o painel."""
    if numero < 1 or numero > 999:
        return erro("Mesa inválida.", 404)
    tamanho = request.args.get("tamanho", "medio")
    if tamanho not in ("grande", "medio", "pequeno"):
        tamanho = "medio"
    return render_template("cartao_mesa.html", tamanho=tamanho,
                           imprimir=parse_bool(request.args.get("imprimir")),
                           **_cartao_mesa_dados([numero]))


@app.route("/dono/mesas-cartoes")
def tela_cartoes_mesas():
    """Cartões de todas as mesas cadastradas, recortáveis na folha A4."""
    cfg = store.obter_config()
    try:
        quantidade = int(request.args.get("quantidade")
                         or cfg.get("quantidade_mesas") or 10)
    except (TypeError, ValueError):
        quantidade = 10
    quantidade = max(1, min(100, quantidade))
    tamanho = request.args.get("tamanho", "pequeno")
    if tamanho not in ("grande", "medio", "pequeno"):
        tamanho = "pequeno"
    return render_template("cartao_mesa.html", tamanho=tamanho,
                           imprimir=parse_bool(request.args.get("imprimir")),
                           **_cartao_mesa_dados(list(range(1, quantidade + 1))))


@app.route("/api/dono/mesas")
def api_dono_mesas():
    cfg = store.obter_config()
    mesas = visao_mesas(cfg)
    return jsonify({"ok": True, "mesas": mesas,
                    "ativas": sum(1 for m in mesas if m["ativa"]),
                    "quantidade_mesas": cfg.get("quantidade_mesas"),
                    "expira_em_segundos": PRESENCA_EXPIRA_SEGUNDOS})


# --------------------------------------------------------------------------
# Rotas — tela do dono
# --------------------------------------------------------------------------
@app.route("/api/dono/pedidos")
def api_dono_pedidos():
    pedidos = [garantir_codigo(p) for p in store.listar_pedidos()]
    return jsonify({"ok": True, "pedidos": pedidos,
                    "resumo": resumo_do_dia(pedidos),
                    "nome_boteco": store.obter_config().get("nome_boteco"),
                    "modo": store.modo})


@app.route("/api/dono/pedidos/<pedido_id>", methods=["PATCH", "POST"])
def api_dono_atualizar_pedido(pedido_id):
    pedido = garantir_codigo(store.obter_pedido(pedido_id))
    if not pedido:
        return erro("Pedido não encontrado.", 404)
    dados = request.get_json(silent=True) or {}
    novo = str(dados.get("status") or "")
    if novo not in STATUS_VALIDOS:
        return erro("Status inválido.")
    atual = pedido.get("status")
    transicoes = {
        "pago": ("aguardando_pix", "aguardando_cartao"),
        "preparando": ("pago",),
        "entregue": ("pago", "preparando"),
        "cancelado": ("aguardando_pix", "aguardando_cartao", "pago",
                      "preparando"),
    }
    if novo in transicoes and atual not in transicoes[novo]:
        return erro(f"Pedido está como '{atual}' e não pode ir para "
                    f"'{novo}' agora.", 409)
    # Anti-calote: confirmar Pix exige o código DESTE pedido.
    if novo == "pago" and pedido["pagamento"].get("forma") == "pix":
        codigo = str(dados.get("codigo_confirmacao") or "").strip().upper()
        if codigo != pedido.get("codigo_confirmacao"):
            return erro("Código de confirmação não bate com este pedido. "
                        "Confira o valor e o nome no seu banco e o código "
                        "na tela do cliente. Print não é pagamento.", 400)
        if not parse_bool(dados.get("viu_na_conta")):
            return erro("Só confirme depois de ver o dinheiro na sua conta.",
                        400)
    pedido["status"] = novo
    if novo == "pago":
        baixar_estoque_pedido(pedido)
        pedido["pagamento"]["status"] = "confirmado"
        pedido["pagamento"]["confirmado_em"] = agora()
        pedido["pagamento"]["confirmado_por"] = (
            "dono_pix" if pedido["pagamento"].get("forma") == "pix"
            else "dono_cartao")
    if novo == "cancelado":
        devolver_estoque_pedido(pedido)
        pedido["pagamento"]["status"] = "cancelado"
    pedido["atualizado_em"] = agora()
    store.salvar_pedido(pedido)
    return jsonify({"ok": True, "pedido": pedido})


@app.route("/api/dono/produtos", methods=["GET", "POST"])
def api_dono_produtos():
    if request.method == "GET":
        return jsonify({"ok": True, "produtos": store.listar_produtos(),
                        "categorias": CATEGORIAS})
    dados = request.get_json(silent=True) or {}
    nome = str(dados.get("nome") or "").strip()
    if len(nome) < 2:
        return erro("Informe o nome do produto.")
    try:
        preco = dinheiro(parse_valor(dados.get("preco")))
    except (TypeError, ValueError):
        return erro("Preço inválido.")
    if preco <= 0:
        return erro("Preço precisa ser maior que zero.")
    ncm = normalizar_ncm(dados.get("ncm"))
    if ncm is None:
        return erro("NCM inválido: use 8 dígitos, ex.: 2203.00.00 "
                    "(ou deixe vazio).")
    if not ncm:  # garantia: bebida conhecida ganha o NCM da tabela
        ncm = ncm_automatico(nome, dados.get("categoria"))
    produto = {
        "id": uuid.uuid4().hex[:12], "nome": nome, "ncm": ncm,
        "categoria": str(dados.get("categoria") or "Petiscos"),
        "preco": preco,
        "descricao": str(dados.get("descricao") or "").strip(),
        "alcoolico": parse_bool(dados.get("alcoolico")),
        "imagem": str(dados.get("imagem") or "").strip(),
        "ativo": parse_bool(dados.get("ativo"), True),
        "ordem": len(store.listar_produtos()), "criado_em": agora(),
        "estoque": max(0, int(dados.get("estoque") or 0)),
        "estoque_minimo": max(0, int(dados.get("estoque_minimo") or 6)),
        "estoque_meta": max(0, int(dados.get("estoque_meta") or 0)),
        "fornecedor": str(dados.get("fornecedor") or "").strip()[:80],
        "fornecedor_whatsapp": re.sub(
            r"\D", "", str(dados.get("fornecedor_whatsapp") or ""))[:13],
        "unidades_por_caixa": max(1, int(dados.get("unidades_por_caixa") or 1)),
        "embalagem": str(dados.get("embalagem")
                         or "Unidade avulsa (sem caixa)"),
        "controlar_estoque": parse_bool(dados.get("controlar_estoque")),
        "codigo": str(dados.get("codigo") or "").strip()[:40],
        "ean": re.sub(r"\D", "", str(dados.get("ean") or ""))[:14],
        "custo": 0.0,
    }
    try:
        produto["custo"] = max(0.0, dinheiro(parse_valor(dados.get("custo"))))
    except (TypeError, ValueError):
        return erro("Custo inválido.")
    store.salvar_produto(produto)
    return jsonify({"ok": True, "produto": produto}), 201


@app.route("/api/dono/produtos/<produto_id>", methods=["PUT", "PATCH", "DELETE"])
def api_dono_produto(produto_id):
    produto = store.obter_produto(produto_id)
    if not produto:
        return erro("Produto não encontrado.", 404)
    if request.method == "DELETE":
        store.excluir_produto(produto_id)
        return jsonify({"ok": True, "excluido": produto_id})
    dados = request.get_json(silent=True) or {}
    nome_antigo = produto.get("nome") or ""
    categoria_antiga = produto.get("categoria") or ""
    ncm_antigo = str(produto.get("ncm") or "").strip()
    if "nome" in dados and str(dados["nome"]).strip():
        produto["nome"] = str(dados["nome"]).strip()
    if "categoria" in dados:
        produto["categoria"] = str(dados["categoria"])
    if "preco" in dados:
        try:
            preco = dinheiro(parse_valor(dados["preco"]))
        except (TypeError, ValueError):
            return erro("Preço inválido.")
        if preco <= 0:
            return erro("Preço precisa ser maior que zero.")
        produto["preco"] = preco
    if "descricao" in dados:
        produto["descricao"] = str(dados["descricao"] or "").strip()
    if "imagem" in dados:
        produto["imagem"] = str(dados["imagem"] or "").strip()
    if "alcoolico" in dados:
        produto["alcoolico"] = parse_bool(dados["alcoolico"])
    if "ativo" in dados:
        produto["ativo"] = parse_bool(dados["ativo"], True)
    for campo, minimo in (("estoque", 0), ("estoque_minimo", 0),
                          ("estoque_meta", 0), ("unidades_por_caixa", 1)):
        if campo in dados:
            try:
                produto[campo] = max(minimo, int(dados[campo]))
            except (TypeError, ValueError):
                return erro("Quantidade de estoque inválida.")
    if "embalagem" in dados:
        produto["embalagem"] = str(dados["embalagem"] or "")
    if "fornecedor" in dados:
        produto["fornecedor"] = str(dados["fornecedor"] or "").strip()[:80]
    if "fornecedor_whatsapp" in dados:
        produto["fornecedor_whatsapp"] = re.sub(
            r"\D", "", str(dados["fornecedor_whatsapp"] or ""))[:13]
    if "controlar_estoque" in dados:
        produto["controlar_estoque"] = parse_bool(dados["controlar_estoque"])
    if "codigo" in dados:
        produto["codigo"] = str(dados["codigo"] or "").strip()[:40]
    if "ean" in dados:
        produto["ean"] = re.sub(r"\D", "", str(dados["ean"] or ""))[:14]
    if "custo" in dados:
        try:
            produto["custo"] = max(
                0.0, dinheiro(parse_valor(dados["custo"])))
        except (TypeError, ValueError):
            return erro("Custo inválido.")
    # NCM na edição: digitado na mão nunca é sobrescrito. Vazio em produto
    # antigo (sem NCM) preenche pelo nome/categoria; trocar nome/categoria
    # só troca o NCM se ele estava vazio ou era o automático anterior.
    if "ncm" in dados:
        ncm = normalizar_ncm(dados.get("ncm"))
        if ncm is None:
            return erro("NCM inválido: use 8 dígitos, ex.: 2203.00.00 "
                        "(ou deixe vazio).")
        if ncm:
            produto["ncm"] = ncm
        elif ncm_antigo:
            produto["ncm"] = ""  # ele apagou na mão: respeitar
        else:
            produto["ncm"] = ncm_automatico(produto.get("nome"),
                                             produto.get("categoria"))
    elif (produto.get("nome") != nome_antigo
          or produto.get("categoria") != categoria_antiga):
        if not ncm_antigo or ncm_antigo == ncm_automatico(
                nome_antigo, categoria_antiga):
            produto["ncm"] = ncm_automatico(produto.get("nome"),
                                             produto.get("categoria"))
    store.salvar_produto(produto)
    return jsonify({"ok": True, "produto": produto})


# --------------------------------------------------------------------------
# Consulta de CNPJ na ReceitaWS (primeiro acesso / cadastro da empresa)
# --------------------------------------------------------------------------
# Só preenche o cadastro: nada é salvo aqui e o dono pode corrigir tudo
# na mão antes de salvar (o manual manda). Sem token, usa a consulta
# pública (limite baixo, só cache da ReceitaWS). Com o token comercial
# na variável de ambiente RECEITAWS_TOKEN, usa a consulta paga pedindo
# dado de no máximo 30 dias. O token NUNCA fica no código, no banco,
# na tela nem na resposta — só no ambiente do servidor (ex.: Render).
RECEITAWS_API = "https://receitaws.com.br/v1/cnpj"
RECEITAWS_TIMEOUT = 15          # segundos; passou disso, erro claro
RECEITAWS_CACHE_SEGUNDOS = 24 * 3600
_receitaws_cache = {}           # cnpj -> (epoch, empresa normalizada)
_receitaws_lock = threading.Lock()


def cnpj_digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


def cnpj_valido(valor):
    """14 dígitos + os dois dígitos verificadores (DV) conferindo."""
    digitos = cnpj_digitos(valor)
    if len(digitos) != 14 or len(set(digitos)) == 1:
        return False
    for tamanho in (12, 13):
        pesos = list(range(tamanho - 7, 1, -1)) + list(range(9, 1, -1))
        soma = sum(int(d) * p for d, p in zip(digitos[:tamanho], pesos))
        resto = soma % 11
        esperado = 0 if resto < 2 else 11 - resto
        if int(digitos[tamanho]) != esperado:
            return False
    return True


def _receitaws_http(cnpj):
    """GET na ReceitaWS. Devolve (status HTTP, dict). Token só do ambiente."""
    token = os.environ.get("RECEITAWS_TOKEN", "").strip()
    caminho = f"{RECEITAWS_API}/{cnpj}"
    cabecalhos = {"Accept": "application/json",
                  "User-Agent": "BarDoZe-Cardapio/1.0"}
    if token:
        caminho += "/days/30"
        cabecalhos["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(caminho, headers=cabecalhos)
    try:
        with urllib.request.urlopen(req, timeout=RECEITAWS_TIMEOUT) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode() or "{}")
        except Exception:
            return exc.code, {}


def _optante(dados, chave):
    bloco = dados.get(chave)
    if isinstance(bloco, dict) and isinstance(bloco.get("optante"), bool):
        return bloco["optante"]
    return None


def _normalizar_empresa_receitaws(cnpj, dados):
    logradouro = str(dados.get("logradouro") or "").strip()
    numero = str(dados.get("numero") or "").strip()
    complemento = str(dados.get("complemento") or "").strip()
    bairro = str(dados.get("bairro") or "").strip()
    endereco = logradouro
    if numero:
        endereco = f"{endereco}, {numero}" if endereco else numero
    if complemento:
        endereco = f"{endereco} - {complemento}" if endereco else complemento
    if bairro:
        endereco = f"{endereco} - {bairro}" if endereco else bairro
    atividade = ""
    principal = dados.get("atividade_principal")
    if isinstance(principal, list) and principal:
        primeiro = principal[0] or {}
        codigo = str(primeiro.get("code") or "").strip()
        texto = str(primeiro.get("text") or "").strip()
        atividade = f"{codigo} - {texto}" if codigo and texto else texto or codigo
    elif isinstance(principal, str):
        atividade = principal.strip()
    telefone = str(dados.get("telefone") or "").split("/")[0].strip()
    return {
        "cnpj": cnpj,
        "razao_social": str(dados.get("nome") or "").strip(),
        "nome_fantasia": str(dados.get("fantasia") or "").strip(),
        "endereco": endereco,
        "cep": str(dados.get("cep") or "").strip(),
        "municipio": str(dados.get("municipio") or "").strip(),
        "uf": str(dados.get("uf") or "").strip().upper()[:2],
        "email": str(dados.get("email") or "").strip(),
        "telefone": telefone,
        "situacao_cadastral": str(dados.get("situacao") or "").strip(),
        "simples_optante": _optante(dados, "simples"),
        "simei_optante": _optante(dados, "simei"),
        "atividade_principal": atividade,
        "cnpj_ultima_atualizacao": str(
            dados.get("ultima_atualizacao") or "").strip(),
    }


@app.route("/api/dono/cnpj/consultar", methods=["POST"])
def api_dono_consultar_cnpj():
    # No primeiro acesso ainda não há senha/sessão: é ali, na tela de
    # criar a senha, que o cadastro da empresa acontece. Depois que a
    # senha existe, a consulta volta a exigir login do dono.
    if tem_senha_dono() and not sessao_dono_valida():
        return jsonify({"ok": False, "login_necessario": True,
                        "erro": "Faça login na tela do dono."}), 401
    dados = request.get_json(silent=True) or {}
    cnpj = cnpj_digitos(dados.get("cnpj"))
    if not cnpj_valido(cnpj):
        return erro("CNPJ inválido: confira os 14 números (com os "
                    "dígitos verificadores) e tente de novo. Se preferir, "
                    "preencha o cadastro na mão — funciona do mesmo jeito.")
    agora_epoch = time.time()
    with _receitaws_lock:
        guardado = _receitaws_cache.get(cnpj)
    if guardado and agora_epoch - guardado[0] < RECEITAWS_CACHE_SEGUNDOS:
        return jsonify({"ok": True, "empresa": guardado[1], "cache": True})
    try:
        status, resp = _receitaws_http(cnpj)
    except (TimeoutError, urllib.error.URLError, OSError):
        return erro("A ReceitaWS demorou demais ou não respondeu agora. "
                    "Tente de novo daqui a pouco ou preencha o cadastro "
                    "na mão.", 504)
    except Exception:
        return erro("Não consegui falar com a ReceitaWS agora. Tente de "
                    "novo daqui a pouco ou preencha o cadastro na mão.", 502)
    if not isinstance(resp, dict):
        resp = {}
    mensagem = str(resp.get("message") or "").strip()
    if status == 429:
        return erro("Limite de consultas de CNPJ atingido por agora "
                    "(a consulta gratuita aceita poucas por minuto). "
                    "Aguarde um minuto e tente de novo, ou preencha o "
                    "cadastro na mão.", 429)
    if status == 402:
        return erro("A cota do plano da ReceitaWS acabou. Confira o plano "
                    "ou preencha o cadastro na mão.", 402)
    if status in (401, 403):
        return erro("A ReceitaWS recusou o acesso. Confira a variável "
                    "RECEITAWS_TOKEN no servidor, ou preencha o cadastro "
                    "na mão.", 502)
    if status == 504:
        return erro("A ReceitaWS demorou demais pra responder. Tente de "
                    "novo daqui a pouco ou preencha o cadastro na mão.", 504)
    if status == 404 or str(resp.get("status") or "").upper() == "ERROR":
        if "inv" in _texto_sem_acento(mensagem):
            return erro("CNPJ inválido pra ReceitaWS: confira os 14 "
                        "números e tente de novo, ou preencha o cadastro "
                        "na mão.")
        return erro("CNPJ não encontrado na ReceitaWS. Confira os números "
                    "ou preencha o cadastro na mão — funciona do mesmo "
                    "jeito.", 404)
    if status != 200:
        return erro(f"A ReceitaWS respondeu com erro (HTTP {status}). "
                    "Tente de novo daqui a pouco ou preencha o cadastro "
                    "na mão.", 502)
    empresa = _normalizar_empresa_receitaws(cnpj, resp)
    with _receitaws_lock:
        _receitaws_cache[cnpj] = (agora_epoch, empresa)
    return jsonify({"ok": True, "empresa": empresa, "cache": False})


@app.route("/api/dono/config", methods=["GET", "PUT", "POST"])
def api_dono_config():
    cfg = store.obter_config()
    if request.method == "GET":
        return jsonify({"ok": True, "config": visao_config_dono(cfg),
                        "modo": store.modo})
    dados = request.get_json(silent=True) or {}
    for campo in ("nome_boteco", "slogan", "whatsapp", "pix_chave",
                  "pix_nome", "pix_cidade", "mp_public_key", "mp_url_publica",
                  "empresa_cartao_nome", "empresa_cartao_whatsapp",
                  "razao_social", "nome_fantasia", "endereco", "cep",
                  "municipio", "email", "situacao_cadastral",
                  "atividade_principal", "cnpj_ultima_atualizacao",
                  "cloudinary_cloud_name", "cloudinary_upload_preset"):
        if campo in dados:
            cfg[campo] = str(dados.get(campo) or "").strip()
    for campo in ("cloudinary_cloud_name", "cloudinary_upload_preset"):
        valor = str(cfg.get(campo) or "").strip()
        if valor and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", valor):
            return erro("Cloudinary: cloud name e preset unsigned só têm "
                        "letras, números, hífen e underline. Não cole "
                        "api_key nem api_secret aqui.")
        cfg[campo] = valor
    if "uf" in dados:
        cfg["uf"] = str(dados.get("uf") or "").strip().upper()[:2]
    if "cnpj" in dados:
        cnpj = cnpj_digitos(dados.get("cnpj"))
        if cnpj and not cnpj_valido(cnpj):
            return erro("CNPJ inválido: confira os 14 números (com os "
                        "dígitos verificadores) ou deixe o campo vazio "
                        "pra salvar o resto do cadastro.")
        cfg["cnpj"] = cnpj
    for campo in ("simples_optante", "simei_optante"):
        if campo in dados:
            valor = dados.get(campo)
            cfg[campo] = valor if isinstance(valor, bool) else None
    if "quantidade_mesas" in dados:
        try:
            cfg["quantidade_mesas"] = max(
                1, min(100, int(dados["quantidade_mesas"])))
        except (TypeError, ValueError):
            return erro("Quantidade de mesas: número de 1 a 100.")
    cfg["mp_url_publica"] = cfg["mp_url_publica"].rstrip("/")
    for campo in ("mp_ativo", "cartao_credito_ativo", "cartao_debito_ativo"):
        if campo in dados:
            cfg[campo] = parse_bool(dados.get(campo))
    if dados.get("mp_modo") in ("teste", "producao"):
        cfg["mp_modo"] = dados["mp_modo"]
    if "parcelas_max" in dados:
        try:
            cfg["parcelas_max"] = max(1, min(12, int(dados["parcelas_max"])))
        except (TypeError, ValueError):
            return erro("Parcelas máximas: número de 1 a 12.")
    for campo in ("taxa_debito_percent", "taxa_credito_1x_percent",
                  "taxa_credito_parcela_extra_percent"):
        if campo in dados:
            try:
                valor = parse_valor(dados[campo])
            except (TypeError, ValueError):
                return erro("Taxa inválida: informe a porcentagem, ex.: 4,99.")
            if valor < 0 or valor >= 50:
                return erro("Taxa precisa ficar entre 0% e 50%.")
            cfg[campo] = valor
    token = str(dados.get("mp_access_token") or "").strip()
    if dados.get("remover_token"):
        cfg["mp_access_token"] = ""
    elif token and "•" not in token:
        cfg["mp_access_token"] = token
    if cfg["mp_ativo"] and not (cfg.get("mp_access_token") or "").strip():
        return erro("Para ativar o cartão, informe o Access Token do "
                    "Mercado Pago da conta do dono.")
    salva = store.salvar_config(cfg)
    return jsonify({"ok": True, "config": visao_config_dono(salva)})


@app.route("/api/dono/config/testar-mercadopago", methods=["POST"])
def api_testar_mp():
    dados = request.get_json(silent=True) or {}
    token = str(dados.get("mp_access_token") or "").strip()
    if not token or "•" in token:
        token = (store.obter_config().get("mp_access_token") or "").strip()
    if not token:
        return erro("Sem Access Token para testar: cole o token do "
                    "Mercado Pago Developers e teste de novo.")
    try:
        status, resp = _mp_http("GET", "/users/me", token)
    except Exception:
        return erro("Não consegui falar com o Mercado Pago agora.", 502)
    if status != 200:
        return erro(f"O Mercado Pago recusou essa credencial (HTTP {status}).",
                    400)
    return jsonify({"ok": True,
                    "mensagem": "Credencial aceita pelo Mercado Pago"
                                + (f" — conta: {resp.get('nickname')}"
                                   if resp.get("nickname") else "") + "."})



# --------------------------------------------------------------------------
# Estoque na tela do dono: abastecer por caixa, alerta de baixo/esgotado
# --------------------------------------------------------------------------
@app.route("/api/dono/estoque")
def api_dono_estoque():
    pedidos = store.listar_pedidos(limite=1000)
    produtos = []
    for p in store.listar_produtos():
        v = visao_produto_publica(p, pedidos)
        # Só pro dono: custo/código/EAN (fora do cardápio do cliente).
        v["custo"] = normalizar_produto(p)["custo"]
        v["codigo"] = normalizar_produto(p)["codigo"]
        v["ean"] = normalizar_produto(p)["ean"]
        v["estoque_baixo"] = bool(
            v["controlar_estoque"] and not v["esgotado"]
            and v["estoque"] <= v["estoque_minimo"])
        v["caixas_aproximadas"] = (
            round(v["estoque"] / v["unidades_por_caixa"], 1)
            if v["unidades_por_caixa"] > 1 else None)
        produtos.append(v)
    alertas = [p for p in produtos if p["esgotado"] or p["estoque_baixo"]]
    return jsonify({"ok": True, "produtos": produtos, "alertas": alertas,
                    "presets": PRESETS_EMBALAGEM,
                    "cloudinary": cloudinary_config(),
                    "categorias": CATEGORIAS})


@app.route("/api/dono/produtos/<produto_id>/estoque", methods=["POST"])
def api_dono_movimentar_estoque(produto_id):
    """tipo=caixa: quantidade de caixas × unidades por caixa.
    tipo=unidades: soma/subtrai unidades. tipo=ajuste: fixa a contagem."""
    produto = store.obter_produto(produto_id)
    if not produto:
        return erro("Produto não encontrado.", 404)
    produto = normalizar_produto(produto)
    dados = request.get_json(silent=True) or {}
    tipo = str(dados.get("tipo") or "")
    try:
        quantidade = int(dados.get("quantidade"))
    except (TypeError, ValueError):
        return erro("Informe a quantidade.")
    if dados.get("unidades_por_caixa") is not None:
        try:
            produto["unidades_por_caixa"] = max(
                1, int(dados["unidades_por_caixa"]))
        except (TypeError, ValueError):
            return erro("Unidades por caixa inválidas.")
    if dados.get("embalagem"):
        produto["embalagem"] = str(dados["embalagem"])
    antes = produto["estoque"]
    if tipo == "caixa":
        if quantidade <= 0:
            return erro("Informe quantas caixas entraram (1, 2, 3...).")
        produto["estoque"] = antes + quantidade * produto["unidades_por_caixa"]
        movimento = (f"entraram {quantidade} caixa(s) de "
                     f"{produto['unidades_por_caixa']} = "
                     f"+{quantidade * produto['unidades_por_caixa']} unidades")
    elif tipo == "unidades":
        if quantidade == 0:
            return erro("Informe quantas unidades entraram ou saíram.")
        produto["estoque"] = max(0, antes + quantidade)
        movimento = f"{quantidade:+d} unidade(s)"
    elif tipo == "ajuste":
        if quantidade < 0:
            return erro("A contagem não pode ser negativa.")
        produto["estoque"] = quantidade
        movimento = f"contagem ajustada para {quantidade} unidades"
    else:
        return erro("Tipo de movimentação inválido.")
    produto["controlar_estoque"] = True
    store.salvar_produto(produto)
    return jsonify({"ok": True, "produto": normalizar_produto(produto),
                    "antes": antes, "movimento": movimento,
                    "mensagem": f"{produto['nome']}: {movimento}. "
                                f"Estoque agora: {produto['estoque']} unidades."})


# --------------------------------------------------------------------------
# Lista de compra pro fornecedor: o que zerou/baixou, em caixas
# --------------------------------------------------------------------------
def meta_estoque(produto):
    """Meta = até onde abastecer. Editável por produto (estoque_meta);
    0/automática = estoque mínimo + 1 caixa, pra não comprar só o mínimo
    e já ficar no alerta de novo."""
    p = normalizar_produto(produto)
    if p["estoque_meta"] > p["estoque_minimo"]:
        return p["estoque_meta"]
    return p["estoque_minimo"] + p["unidades_por_caixa"]


def _chave_fornecedor(nome):
    texto = unicodedata.normalize("NFKD", str(nome or "").strip().lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto)


def item_lista_compra(produto, pedidos):
    p = normalizar_produto(produto)
    if not p["controlar_estoque"]:
        return None
    disponivel = estoque_disponivel(p, pedidos)
    if disponivel is None or disponivel > p["estoque_minimo"]:
        return None
    meta = meta_estoque(p)
    falta = max(1, meta - disponivel)
    caixas = math.ceil(falta / p["unidades_por_caixa"])
    return {
        "produto_id": p["id"], "nome": p["nome"], "categoria": p["categoria"],
        "imagem": p.get("imagem") or "", "embalagem": p["embalagem"],
        "estoque": p["estoque"], "estoque_disponivel": disponivel,
        "estoque_minimo": p["estoque_minimo"], "estoque_meta": meta,
        "meta_automatica": not (p["estoque_meta"] > p["estoque_minimo"]),
        "falta_unidades": falta,
        "unidades_por_caixa": p["unidades_por_caixa"],
        "caixas_sugeridas": caixas,
        "unidades_sugeridas": caixas * p["unidades_por_caixa"],
        "situacao": "zerado" if disponivel <= 0 else "baixo",
        "fornecedor": p["fornecedor"],
        "fornecedor_whatsapp": p["fornecedor_whatsapp"],
    }


def _link_whatsapp(numero, texto):
    digitos = re.sub(r"\D", "", str(numero or ""))
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    if len(digitos) not in (12, 13):
        return ""
    return ("https://wa.me/" + digitos + "?text="
            + urllib.parse.quote(texto))


def texto_lista_compra(nome_boteco, grupo):
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y")
    linhas = [f"🛒 Lista de compra — {nome_boteco} ({hoje})",
              f"Fornecedor: {grupo['fornecedor']}", ""]
    for item in grupo["itens"]:
        linhas.append(
            f"• {item['caixas_sugeridas']} caixa(s) de {item['nome']} "
            f"({item['unidades_por_caixa']} un. por caixa = "
            f"{item['unidades_sugeridas']} un.)")
    linhas += ["", "Pode separar pra mim, por favor? Obrigado!"]
    return "\n".join(linhas)


def gerar_lista_compra(fornecedor_filtro=None):
    cfg = store.obter_config()
    pedidos = store.listar_pedidos(limite=1000)
    grupos = {}
    for produto in store.listar_produtos():
        item = item_lista_compra(produto, pedidos)
        if not item:
            continue
        nome_forn = item["fornecedor"] or "Sem fornecedor"
        chave = _chave_fornecedor(nome_forn)
        if fornecedor_filtro and chave != _chave_fornecedor(fornecedor_filtro):
            continue
        grupo = grupos.setdefault(chave, {
            "fornecedor": nome_forn, "chave": chave,
            "whatsapp": "", "itens": []})
        if not grupo["whatsapp"] and item["fornecedor_whatsapp"]:
            grupo["whatsapp"] = item["fornecedor_whatsapp"]
        grupo["itens"].append(item)
    lista_grupos = sorted(grupos.values(),
                          key=lambda g: (g["fornecedor"] == "Sem fornecedor",
                                         g["fornecedor"].lower()))
    for grupo in lista_grupos:
        grupo["itens"].sort(key=lambda i: (i["categoria"], i["nome"].lower()))
        grupo["total_caixas"] = sum(i["caixas_sugeridas"]
                                    for i in grupo["itens"])
        grupo["total_unidades"] = sum(i["unidades_sugeridas"]
                                      for i in grupo["itens"])
        grupo["texto"] = texto_lista_compra(cfg.get("nome_boteco"), grupo)
        grupo["whatsapp_link"] = _link_whatsapp(grupo["whatsapp"],
                                                grupo["texto"])
    return {
        "nome_boteco": cfg.get("nome_boteco"),
        "data": datetime.now(ZoneInfo("America/Sao_Paulo"))
                .strftime("%d/%m/%Y"),
        "grupos": lista_grupos,
        "total_itens": sum(len(g["itens"]) for g in lista_grupos),
        "total_caixas": sum(g["total_caixas"] for g in lista_grupos),
        "fornecedores": sorted({(normalizar_produto(p)["fornecedor"]
                                 or "Sem fornecedor")
                                for p in store.listar_produtos()
                                if normalizar_produto(p)["controlar_estoque"]}),
    }


@app.route("/api/dono/lista-compra")
def api_dono_lista_compra():
    return jsonify({"ok": True,
                    **gerar_lista_compra(request.args.get("fornecedor"))})


@app.route("/dono/lista-compra")
def tela_lista_compra_imprimir():
    lista = gerar_lista_compra(request.args.get("fornecedor"))
    return render_template("lista_compra.html", lista=lista)


@app.route("/dono/lista-compra.txt")
def lista_compra_texto():
    lista = gerar_lista_compra(request.args.get("fornecedor"))
    if lista["grupos"]:
        texto = "\n\n".join(g["texto"] for g in lista["grupos"])
    else:
        texto = (f"Lista de compra — {lista['nome_boteco']} "
                 f"({lista['data']})\n\nNada pra comprar agora. "
                 "Estoque acima do mínimo. 🍺")
    return Response(texto + "\n", mimetype="text/plain; charset=utf-8",
                    headers={"Content-Disposition":
                             'attachment; filename="lista-de-compra.txt"'})


@app.route("/dono/lista-compra.pdf")
def lista_compra_pdf():
    lista = gerar_lista_compra(request.args.get("fornecedor"))
    linhas = [f"Lista de compra - {lista['nome_boteco']} ({lista['data']})", ""]
    if not lista["grupos"]:
        linhas.append("Nada pra comprar agora. Estoque acima do minimo.")
    for grupo in lista["grupos"]:
        linhas.append(f"Fornecedor: {grupo['fornecedor']}"
                      + (f" - WhatsApp {grupo['whatsapp']}"
                         if grupo["whatsapp"] else ""))
        for item in grupo["itens"]:
            linhas.append(
                f"- {item['caixas_sugeridas']} caixa(s) de {item['nome']} "
                f"({item['unidades_por_caixa']} un. por caixa = "
                f"{item['unidades_sugeridas']} un.) - tem "
                f"{item['estoque_disponivel']}, meta {item['estoque_meta']}")
        linhas.append(f"  Total: {grupo['total_caixas']} caixa(s), "
                      f"{grupo['total_unidades']} unidades")
        linhas.append("")
    return Response(gerar_pdf_texto(linhas), mimetype="application/pdf",
                    headers={"Content-Disposition":
                             'attachment; filename="lista-de-compra.pdf"'})


@app.route("/api/dono/lista-compra/entrada", methods=["POST"])
def api_dono_lista_compra_entrada():
    """Recebeu a compra: dá entrada em caixas de vários itens de uma vez.
    A chave de idempotência impede duplicar se apertar duas vezes."""
    dados = request.get_json(silent=True) or {}
    chave = str(dados.get("chave_idempotencia") or "").strip()
    if len(chave) < 8:
        return erro("Faltou a chave da entrada. Gere a lista de novo.")
    itens = dados.get("itens") or []
    if not itens:
        return erro("Nenhum item na lista pra dar entrada.")
    planejados = []
    for item in itens:
        produto = store.obter_produto(str(item.get("produto_id") or ""))
        if not produto:
            return erro("Um produto da lista não existe mais. "
                        "Gere a lista de novo.", 404)
        produto = normalizar_produto(produto)
        try:
            caixas = int(item.get("caixas"))
        except (TypeError, ValueError):
            return erro(f"Caixas inválidas para {produto['nome']}.")
        if caixas < 0 or caixas > 999:
            return erro(f"Caixas inválidas para {produto['nome']}.")
        if caixas:
            planejados.append((produto, caixas))
    if not planejados:
        return erro("Informe pelo menos 1 caixa em algum item.")
    registro = {"criado_em": agora(),
                "itens": [{"produto_id": p["id"], "nome": p["nome"],
                           "caixas": c,
                           "unidades": c * p["unidades_por_caixa"]}
                          for p, c in planejados]}
    if not store.registrar_compra_estoque(chave, registro):
        return jsonify({"ok": True, "ja_processado": True,
                        "mensagem": "Essa entrada já tinha sido feita. "
                                    "Não somei de novo.",
                        "lista": gerar_lista_compra()})
    atualizados = []
    for produto, caixas in planejados:
        produto["estoque"] += caixas * produto["unidades_por_caixa"]
        produto["controlar_estoque"] = True
        store.salvar_produto(produto)
        atualizados.append({"produto_id": produto["id"],
                            "nome": produto["nome"], "caixas": caixas,
                            "unidades": caixas * produto["unidades_por_caixa"],
                            "estoque_agora": produto["estoque"]})
    total_unidades = sum(a["unidades"] for a in atualizados)
    return jsonify({"ok": True, "ja_processado": False,
                    "atualizados": atualizados,
                    "mensagem": f"✅ Entrada feita: {len(atualizados)} "
                                f"produto(s), {total_unidades} unidades "
                                "somadas no estoque.",
                    "lista": gerar_lista_compra()})



# --------------------------------------------------------------------------
# Nota fiscal de entrada (XML NF-e ou PDF DANFE) -> estoque
# --------------------------------------------------------------------------
# Fluxo do dono, dentro da aba Estoque: envia o arquivo, o sistema LÊ e
# mostra a conferência (nada gravado ainda), o dono corrige quantidade/
# custo/preço e casa cada item com produto existente ou cria novo, e só
# ao confirmar soma no estoque, atualiza custo e guarda a compra (com o
# arquivo, no mesmo registro de compras do estoque — sem credencial
# nova). Nota repetida (mesma chave NF-e, ou mesmo arquivo) avisa e só
# entra de novo se o dono confirmar de propósito. Produto sem foto: ao
# confirmar, a tela pede a imagem de cada um (Cloudinary unsigned, igual
# aos outros sistemas) e dá pra pular e fazer depois.
NOTA_TAMANHO_MAX = 5 * 1024 * 1024


@app.errorhandler(413)
def arquivo_grande_demais(_exc):
    return erro("Arquivo grande demais. A nota de entrada aceita XML ou "
                "PDF de até 5 MB.", 413)


def _float_xml(valor):
    try:
        return float(str(valor or "").strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _float_br(valor):
    """'1.234,56' -> 1234.56; '24,0000' -> 24.0; '3.50' -> 3.5."""
    texto = str(valor or "").strip().replace("R$", "").replace(" ", "")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return float(texto)
    except (TypeError, ValueError):
        return 0.0


def _categoria_sugerida(nome):
    n = _texto_sem_acento(nome)
    if re.search(r"\b(cerveja|chopp|vinho|espumante)\b", n):
        return "Cervejas"
    if re.search(r"\b(refrigerante|refri|coca|fanta|sprite|pepsi|guarana|"
                 r"soda|tonica)\b", n):
        return "Refrigerantes"
    if re.search(r"\b(cachaca|vodka|vodca|whisky|uisque|gin|rum|licor|"
                 r"dose|conhaque|tequila)\b", n):
        return "Doses"
    if re.search(r"\b(agua|suco|energetico|cha|cafe)\b", n):
        return "Sem Álcool"
    if re.search(r"\b(batata|calabresa|frango|porcao|pastel)\b", n):
        return "Porções"
    return "Petiscos"


def _alcoolico_sugerido(nome, categoria):
    n = _texto_sem_acento(nome)
    if re.search(r"sem alcool|zero alcool|0[.,]0", n):
        return False
    return categoria in ("Cervejas", "Doses") or bool(re.search(
        r"\b(cerveja|chopp|vinho|espumante|cachaca|vodka|vodca|whisky|"
        r"uisque|gin|rum|licor|conhaque|tequila)\b", n))


def _item_nota(nome, codigo="", ean="", ncm="", unidade="UN",
               quantidade=0.0, custo_unitario=0.0, total=0.0):
    nome = re.sub(r"\s+", " ", str(nome or "")).strip()[:120]
    ean_digitos = re.sub(r"\D", "", str(ean or ""))
    if ean_digitos in ("", "0") or len(ean_digitos) < 8:
        ean_digitos = ""  # "SEM GTIN" e afins não casam com nada
    quantidade = float(quantidade or 0)
    total = dinheiro(total) if total else dinheiro(quantidade
                                                  * custo_unitario)
    # Estoque do boteco conta UNIDADES inteiras. A quantidade da nota é
    # o ponto de partida (24 UN = 24); se a nota vier em caixa (2 CX),
    # o dono corrige na conferência pra unidades (2 CX de 12 = 24) e o
    # custo por unidade recalcula pelo total do item.
    qtd_estoque = max(1, int(round(quantidade))) if quantidade > 0 else 1
    custo_unidade = dinheiro(total / qtd_estoque) if total > 0 \
        else dinheiro(custo_unitario)
    categoria = _categoria_sugerida(nome)
    return {
        "nome": nome,
        "codigo": str(codigo or "").strip()[:40],
        "ean": ean_digitos[:14],
        "ncm": normalizar_ncm(ncm) or "",
        "unidade": str(unidade or "UN").strip().upper()[:6] or "UN",
        "quantidade_nota": quantidade,
        "quantidade_estoque": qtd_estoque,
        "custo_unitario_nota": dinheiro(custo_unitario),
        "custo": custo_unidade,
        "total": total,
        "categoria_sugerida": categoria,
        "alcoolico_sugerido": _alcoolico_sugerido(nome, categoria),
    }


def _xml_local(tag):
    return str(tag).rsplit("}", 1)[-1]


def _xml_filho(elem, nome):
    if elem is None:
        return None
    return next((f for f in elem if _xml_local(f.tag) == nome), None)


def _xml_texto(elem, nome, padrao=""):
    filho = _xml_filho(elem, nome)
    if filho is None or filho.text is None:
        return padrao
    return filho.text.strip()


def ler_nota_xml(conteudo):
    """XML completo da NF-e (nfeProc ou NFe). ValueError = erro claro."""
    if b"<!DOCTYPE" in conteudo.upper() or b"<!ENTITY" in conteudo.upper():
        raise ValueError("Esse XML tem declaração estranha (DOCTYPE/"
                         "ENTITY) e foi recusado por segurança. Peça o "
                         "XML original da NF-e ao fornecedor.")
    try:
        raiz = ET.fromstring(conteudo)
    except ET.ParseError:
        raise ValueError("Não consegui ler esse arquivo como XML da NF-e. "
                         "Confira se é o XML completo da nota (não o "
                         "resumo) ou envie o PDF do DANFE.")
    inf = next((e for e in raiz.iter() if _xml_local(e.tag) == "infNFe"),
               None)
    if inf is None:
        if any(_xml_local(e.tag) == "resNFe" for e in raiz.iter()):
            raise ValueError("Esse é o XML de RESUMO da nota, sem os "
                             "itens. Peça ao fornecedor o XML completo "
                             "da NF-e (o que vem com os produtos).")
        raise ValueError("Esse XML não parece uma NF-e: não achei os dados "
                         "da nota (infNFe). Confira o arquivo ou envie o "
                         "PDF do DANFE.")
    ide = _xml_filho(inf, "ide")
    emit = _xml_filho(inf, "emit")
    total_elem = _xml_filho(_xml_filho(inf, "total"), "ICMSTot")
    chave = re.sub(r"\D", "", str(inf.get("Id") or ""))
    if len(chave) != 44:
        prot = next((e for e in raiz.iter()
                     if _xml_local(e.tag) == "chNFe"), None)
        chave = re.sub(r"\D", "", prot.text or "") if prot is not None \
            else ""
    data_bruta = _xml_texto(ide, "dhEmi") or _xml_texto(ide, "dEmi")
    data = data_bruta[:10] if re.match(r"\d{4}-\d{2}-\d{2}", data_bruta) \
        else ""
    itens = []
    for det in inf:
        if _xml_local(det.tag) != "det":
            continue
        prod = _xml_filho(det, "prod")
        if prod is None:
            continue
        nome = _xml_texto(prod, "xProd")
        if not nome:
            continue
        qtd = _float_xml(_xml_texto(prod, "qCom")) \
            or _float_xml(_xml_texto(prod, "qTrib"))
        custo_un = _float_xml(_xml_texto(prod, "vUnCom")) \
            or _float_xml(_xml_texto(prod, "vUnTrib"))
        itens.append(_item_nota(
            nome,
            codigo=_xml_texto(prod, "cProd"),
            ean=_xml_texto(prod, "cEAN") or _xml_texto(prod, "cEANTrib"),
            ncm=_xml_texto(prod, "NCM"),
            unidade=_xml_texto(prod, "uCom") or _xml_texto(prod, "uTrib"),
            quantidade=qtd, custo_unitario=custo_un,
            total=_float_xml(_xml_texto(prod, "vProd"))))
    if not itens:
        raise ValueError("Li a NF-e, mas ela não trouxe nenhum item de "
                         "produto. Confira se é a nota de compra certa.")
    total = _float_xml(_xml_texto(total_elem, "vNF")) \
        or sum(i["total"] for i in itens)
    return {
        "fonte": "xml", "precisa_conferencia": False,
        "fornecedor": (_xml_texto(emit, "xNome")
                       or _xml_texto(emit, "xFant"))[:120],
        "fornecedor_cnpj": re.sub(
            r"\D", "", _xml_texto(emit, "CNPJ") or _xml_texto(emit, "CPF")),
        "chave_nfe": chave if len(chave) == 44 else "",
        "numero": _xml_texto(ide, "nNF"), "serie": _xml_texto(ide, "serie"),
        "data": data, "total": dinheiro(total), "itens": itens,
        "avisos": [],
    }


def _pdf_texto_stdlib(conteudo):
    """Texto de PDF sem biblioteca nova: descomprime os fluxos e junta
    os pedaços de texto (Tj/TJ). DANFE gerado por sistema costuma ter
    texto de verdade; PDF escaneado (foto) não tem — aí volta vazio."""
    pedacos = []
    for fluxo in re.findall(rb"stream\r?\n(.*?)endstream", conteudo,
                            re.DOTALL):
        bruto = fluxo  # fluxo sem compressão: texto direto
        for tentativa in (fluxo.strip(b"\r\n"),):
            try:
                bruto = zlib.decompress(tentativa)
                break
            except zlib.error:
                pass
            try:  # ASCII85 + Flate (comum em gerador de DANFE)
                bruto = zlib.decompress(
                    base64.a85decode(tentativa, adobe=True))
                break
            except Exception:
                pass
            try:
                bruto = zlib.decompress(base64.a85decode(tentativa))
                break
            except Exception:
                pass
        texto = bruto.decode("latin-1", "ignore")
        for m in re.finditer(
                r"\((?:\\.|[^()\\])*\)\s*(?:Tj|'|\")"
                r"|\[(?:[^\]])*\]\s*TJ"
                r"|<([0-9A-Fa-f\s]+)>\s*Tj"
                r"|T\*|\bTd\b|\bTD\b", texto):
            trecho = m.group(0)
            if trecho in ("T*", "Td", "TD"):
                pedacos.append("\n")
            elif m.group(1):
                hexa = re.sub(r"\s", "", m.group(1))
                try:
                    dados = bytes.fromhex(hexa)
                    pedacos.append(dados.decode(
                        "utf-16-be" if dados[:2] == b"\xfe\xff"
                        else "latin-1", "ignore"))
                except ValueError:
                    pass
            else:
                for s in re.findall(r"\((?:\\.|[^()\\])*\)", trecho):
                    s = s[1:-1].replace("\\(", "(").replace("\\)", ")") \
                        .replace("\\\\", "\\")
                    pedacos.append(s)
                pedacos.append(" ")
    return "".join(pedacos)


def _extrair_texto_pdf(conteudo):
    try:
        from pypdf import PdfReader
        leitor = PdfReader(io.BytesIO(conteudo))
        texto = "\n".join((pagina.extract_text() or "")
                          for pagina in leitor.pages)
        if len(texto.strip()) >= 20:
            return texto
    except Exception:
        pass  # sem pypdf ou PDF difícil: tenta o leitor da casa
    return _pdf_texto_stdlib(conteudo)


def ler_nota_pdf(conteudo):
    """PDF do DANFE: extrai o texto e TENTA os campos. Leitura de PDF
    sempre precisa de conferência do dono antes de gravar."""
    texto = _extrair_texto_pdf(conteudo)
    if len(texto.strip()) < 20:
        raise ValueError("Não achei texto nesse PDF — parece foto/"
                         "escaneado, e leitura de foto não é garantida. "
                         "Peça o XML da NF-e ao fornecedor (leitura "
                         "certinha) ou o PDF original do DANFE.")
    linhas = [re.sub(r"\s+", " ", linha).strip()
              for linha in texto.splitlines()]
    linhas = [linha for linha in linhas if linha]
    junto = "\n".join(linhas)

    chave = ""
    for m in re.finditer(r"(?:\d{4}[\s.]?){10}\d{4}", junto):
        digitos = re.sub(r"\D", "", m.group(0))
        if len(digitos) == 44:
            chave = digitos
            break
    numero = ""
    m = re.search(r"NF-?e[^0-9]{0,30}?N[º°o.]?\s*0*([\d.]{1,12})", junto,
                  re.IGNORECASE) or re.search(
        r"N[ÚU]MERO\s*[:.]?\s*0*([\d.]{1,12})", junto, re.IGNORECASE)
    if m:
        numero = m.group(1).strip(".")
    serie = ""
    m = re.search(r"S[ÉE]RIE\s*[:.]?\s*(\d{1,3})", junto, re.IGNORECASE)
    if m:
        serie = m.group(1)
    data = ""
    m = re.search(r"EMISS[ÃA]O[^0-9]{0,30}?(\d{2})/(\d{2})/(\d{4})",
                  junto, re.IGNORECASE) or re.search(
        r"(\d{2})/(\d{2})/(\d{4})", junto)
    if m:
        data = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    fornecedor = ""
    m = re.search(r"RECEBEMOS DE\s+(.+?)(?:\s+OS PRODUTOS|\s+CNPJ|$)",
                  junto, re.IGNORECASE)
    if m:
        fornecedor = m.group(1).strip(" .:-")[:120]
    cnpj = ""
    m = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", junto)
    if m:
        cnpj = re.sub(r"\D", "", m.group(0))

    itens, vistos = [], set()
    padrao_item = re.compile(
        r"^(?P<codigo>[A-Za-z0-9][A-Za-z0-9._/-]{0,19})\s+"
        r"(?P<nome>.{3,80}?)\s+"
        r"(?P<ncm>\d{4}\.?\d{2}\.?\d{2})\b"
        r"(?:\s+\d{3,4}){0,2}\s+"
        r"(?P<un>[A-Za-z]{1,6})\s+"
        r"(?P<qtd>[\d.,]+)\s+(?P<vun>[\d.,]+)\s+(?P<vtot>[\d.,]+)")
    for linha in linhas:
        m = padrao_item.match(linha)
        if not m or linha in vistos:
            continue
        vistos.add(linha)
        itens.append(_item_nota(
            m.group("nome"), codigo=m.group("codigo"), ncm=m.group("ncm"),
            unidade=m.group("un"), quantidade=_float_br(m.group("qtd")),
            custo_unitario=_float_br(m.group("vun")),
            total=_float_br(m.group("vtot"))))

    total = 0.0
    m = re.search(r"VALOR TOTAL DA NOTA[^0-9]{0,40}?([\d.]+,\d{2})",
                  junto, re.IGNORECASE) or re.search(
        r"VALOR TOTAL DOS PRODUTOS[^0-9]{0,40}?([\d.]+,\d{2})",
        junto, re.IGNORECASE)
    if m:
        total = _float_br(m.group(1))
    if not total:
        total = sum(i["total"] for i in itens)

    avisos = ["Leitura de PDF: confira cada item, quantidade e custo "
              "antes de confirmar — o PDF pode ter embaralhado as "
              "colunas. O XML da NF-e lê certinho."]
    if not itens:
        avisos.append("Não consegui separar os itens desse PDF. "
                      "Adicione os itens na mão na conferência abaixo, "
                      "ou peça o XML da NF-e ao fornecedor.")
    return {
        "fonte": "pdf", "precisa_conferencia": True,
        "fornecedor": fornecedor, "fornecedor_cnpj": cnpj,
        "chave_nfe": chave, "numero": numero, "serie": serie,
        "data": data, "total": dinheiro(total), "itens": itens,
        "avisos": avisos,
    }


def _nome_comparavel(nome):
    texto = _texto_sem_acento(nome)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", texto)).strip()


def _casar_item(item, produtos):
    """Produto existente sugerido pro item: EAN, código, nome igual ou
    nome parecido (esse último marcado pra conferir)."""
    if item.get("ean"):
        for p in produtos:
            if p.get("ean") and p["ean"] == item["ean"]:
                return p, "ean"
    if item.get("codigo"):
        for p in produtos:
            if p.get("codigo") and p["codigo"].lower() == \
                    item["codigo"].lower():
                return p, "codigo"
    alvo = _nome_comparavel(item.get("nome"))
    if alvo:
        for p in produtos:
            if _nome_comparavel(p.get("nome")) == alvo:
                return p, "nome"
        melhor, melhor_nota = None, 0.0
        for p in produtos:
            nome_p = _nome_comparavel(p.get("nome"))
            if not nome_p:
                continue
            nota = SequenceMatcher(None, alvo, nome_p).ratio()
            if alvo in nome_p or nome_p in alvo:
                nota = max(nota, 0.9)
            if nota > melhor_nota:
                melhor, melhor_nota = p, nota
        if melhor is not None and melhor_nota >= 0.85:
            return melhor, "parecido"
    return None, "nenhum"


def _chave_compra_nota(nota, arquivo_sha256):
    chave = re.sub(r"\D", "", str(nota.get("chave_nfe") or ""))
    if len(chave) == 44:
        return f"nfe:{chave}"
    return f"nota:{arquivo_sha256}"


def _resumo_compra(registro):
    if not registro:
        return None
    return {k: registro.get(k) for k in (
        "id", "tipo", "criado_em", "fornecedor", "fornecedor_cnpj",
        "chave_nfe", "numero", "serie", "data", "total", "fonte",
        "arquivo_nome", "arquivo_tipo", "arquivo_tamanho",
        "arquivo_sha256", "duplicada_de")}


@app.route("/api/dono/nota-entrada/ler", methods=["POST"])
def api_dono_nota_entrada_ler():
    """Lê XML/PDF e devolve a conferência. NÃO grava nada ainda."""
    arquivo = request.files.get("arquivo")
    if arquivo is None or not arquivo.filename:
        return erro("Escolha o arquivo da nota: XML da NF-e ou PDF do "
                    "DANFE.")
    conteudo = arquivo.read()
    if not conteudo:
        return erro("Esse arquivo veio vazio. Confira e envie de novo.")
    if len(conteudo) > NOTA_TAMANHO_MAX:
        return erro("Arquivo grande demais (máximo 5 MB). O XML da NF-e "
                    "é bem pequeno; se for PDF, envie o DANFE original.")
    nome_arquivo = os.path.basename(arquivo.filename)[:120]
    if conteudo.startswith(b"%PDF"):
        tipo = "pdf"
    elif conteudo.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
        tipo = "xml"
    else:
        return erro("Arquivo não reconhecido: envie o XML da NF-e ou o "
                    "PDF do DANFE da compra.")
    try:
        nota = ler_nota_xml(conteudo) if tipo == "xml" \
            else ler_nota_pdf(conteudo)
    except ValueError as exc:
        return erro(str(exc))
    sha = hashlib.sha256(conteudo).hexdigest()
    produtos = [normalizar_produto(p) for p in store.listar_produtos()]
    for item in nota["itens"]:
        existente, casamento = _casar_item(item, produtos)
        item["casamento"] = casamento
        item["produto_id_sugerido"] = existente["id"] if existente else ""
        item["produto_existente"] = {
            "id": existente["id"], "nome": existente["nome"],
            "estoque": existente["estoque"], "preco": existente["preco"],
            "imagem": existente.get("imagem") or "",
            "custo": existente["custo"],
            "unidades_por_caixa": existente["unidades_por_caixa"],
        } if existente else None
        # Preço de venda: o atual se já existe; vazio se é novo (sem
        # inventar margem — o dono digita, ou deixa vazio e o produto
        # nasce escondido do cardápio até ele definir o preço).
        item["preco_venda"] = existente["preco"] if existente else ""
    ja_existe = store.obter_compra_estoque(_chave_compra_nota(nota, sha))
    return jsonify({
        "ok": True, "nota": nota,
        "arquivo": {"nome": nome_arquivo, "tipo": tipo,
                    "tamanho": len(conteudo), "sha256": sha,
                    "conteudo_b64": base64.b64encode(conteudo).decode()},
        "produtos": [{"id": p["id"], "nome": p["nome"],
                      "preco": p["preco"], "estoque": p["estoque"],
                      "imagem": p.get("imagem") or "",
                      "categoria": p.get("categoria") or "",
                      "unidades_por_caixa": p["unidades_por_caixa"]}
                     for p in produtos],
        "categorias": CATEGORIAS,
        "cloudinary": cloudinary_config(),
        "ja_existe": _resumo_compra(ja_existe),
    })


@app.route("/api/dono/nota-entrada/confirmar", methods=["POST"])
def api_dono_nota_entrada_confirmar():
    """Confirma a conferência: soma estoque, atualiza custo, cria produto
    novo sem foto (a tela pede a imagem em seguida, podendo pular) e
    guarda a compra com o arquivo. Duplicada só com confirmação extra."""
    dados = request.get_json(silent=True) or {}
    nota = dados.get("nota") or {}
    arquivo = dados.get("arquivo") or {}
    try:
        conteudo = base64.b64decode(
            str(arquivo.get("conteudo_b64") or ""), validate=True)
    except Exception:
        return erro("O arquivo da nota se perdeu no caminho. Envie a "
                    "nota de novo pra conferir e confirmar.")
    if not conteudo or len(conteudo) > NOTA_TAMANHO_MAX:
        return erro("Arquivo da nota inválido ou grande demais (máximo "
                    "5 MB). Envie a nota de novo.")
    sha = hashlib.sha256(conteudo).hexdigest()
    fornecedor = str(nota.get("fornecedor") or "").strip()[:120]
    chave_nfe = re.sub(r"\D", "", str(nota.get("chave_nfe") or ""))
    if chave_nfe and len(chave_nfe) != 44:
        return erro("Chave da NF-e inválida: são 44 números. Confira ou "
                    "apague a chave pra guardar só pelo arquivo.")
    try:
        total_nota = dinheiro(parse_valor(nota.get("total")))
    except (TypeError, ValueError):
        return erro("Total da nota inválido.")

    itens_brutos = dados.get("itens") or []
    if not isinstance(itens_brutos, list) or len(itens_brutos) > 500:
        return erro("Lista de itens da nota inválida.")
    planejados = []
    for bruto in itens_brutos:
        if not isinstance(bruto, dict) or not parse_bool(
                bruto.get("incluir"), True):
            continue
        nome = re.sub(r"\s+", " ",
                      str(bruto.get("nome") or "")).strip()[:120]
        if len(nome) < 2:
            return erro("Um item da nota ficou sem nome. Confira a "
                        "conferência antes de confirmar.")
        try:
            qtd = int(bruto.get("quantidade_estoque"))
            custo = dinheiro(parse_valor(bruto.get("custo")))
            preco = dinheiro(parse_valor(bruto.get("preco_venda")))
            por_caixa = max(1, int(bruto.get("unidades_por_caixa") or 1))
        except (TypeError, ValueError):
            return erro(f"Quantidade, custo ou preço inválido em "
                        f"“{nome}”. Confira os números.")
        if qtd <= 0 or qtd > 100000:
            return erro(f"Quantidade que entra no estoque inválida em "
                        f"“{nome}”: informe as unidades (ex.: 2 caixas "
                        f"de 12 = 24).")
        if custo < 0 or preco < 0:
            return erro(f"Custo/preço não pode ser negativo em “{nome}”.")
        ncm = normalizar_ncm(bruto.get("ncm"))
        if ncm is None:
            return erro(f"NCM inválido em “{nome}”: use 8 dígitos, ex.: "
                        f"2203.00.00 (ou deixe vazio).")
        produto_id = str(bruto.get("produto_id") or "").strip()
        produto = store.obter_produto(produto_id) if produto_id else None
        if produto_id and not produto:
            return erro(f"O produto casado com “{nome}” não existe mais. "
                        f"Envie a nota de novo pra conferir.")
        categoria = str(bruto.get("categoria") or "").strip()
        if categoria not in CATEGORIAS:
            categoria = _categoria_sugerida(nome)
        planejados.append({
            "produto": normalizar_produto(produto) if produto else None,
            "nome": nome, "quantidade_estoque": qtd, "custo": custo,
            "preco_venda": preco, "unidades_por_caixa": por_caixa,
            "categoria": categoria,
            "alcoolico": parse_bool(bruto.get("alcoolico")),
            "codigo": str(bruto.get("codigo") or "").strip()[:40],
            "ean": re.sub(r"\D", "", str(bruto.get("ean") or ""))[:14],
            "ncm": ncm, "unidade": str(bruto.get("unidade")
                                       or "UN").strip().upper()[:6],
            "quantidade_nota": _float_xml(bruto.get("quantidade_nota")),
            "total_item": dinheiro(qtd * custo),
        })
    if not planejados:
        return erro("Nenhum item marcado pra entrar. Marque pelo menos "
                    "um item da nota.")

    chave = _chave_compra_nota({"chave_nfe": chave_nfe}, sha)
    confirmar_duplicada = parse_bool(dados.get("confirmar_duplicada"))
    existente = store.obter_compra_estoque(chave)
    if existente and not confirmar_duplicada:
        return jsonify({
            "ok": False, "duplicada": True,
            "erro": "⚠️ Essa nota já entrou antes"
                    + (f" (NF-e nº {existente.get('numero')})"
                       if existente.get("numero") else "")
                    + ". Nada foi somado de novo. Se foi compra repetida "
                      "de verdade, confirme de propósito.",
            "ja_existe": _resumo_compra(existente)}), 409

    compra_id = uuid.uuid4().hex[:16]
    registro = {
        "id": compra_id, "tipo": "nota_entrada", "criado_em": agora(),
        "fornecedor": fornecedor,
        "fornecedor_cnpj": re.sub(
            r"\D", "", str(nota.get("fornecedor_cnpj") or ""))[:14],
        "chave_nfe": chave_nfe,
        "numero": str(nota.get("numero") or "").strip()[:20],
        "serie": str(nota.get("serie") or "").strip()[:10],
        "data": str(nota.get("data") or "").strip()[:10],
        "total": total_nota,
        "fonte": "pdf" if arquivo.get("tipo") == "pdf" else "xml",
        "arquivo_nome": os.path.basename(
            str(arquivo.get("nome") or "nota"))[:120],
        "arquivo_tipo": "pdf" if arquivo.get("tipo") == "pdf" else "xml",
        "arquivo_tamanho": len(conteudo), "arquivo_sha256": sha,
        "arquivo_conteudo_b64": base64.b64encode(conteudo).decode(),
        "duplicada_de": chave if existente else "",
        "itens": [],
    }
    # Registra a compra ANTES de somar (mesma trava da lista de compra):
    # apertar duas vezes / nota repetida não soma o estoque de novo.
    chave_registro = chave if not existente else \
        f"{chave}:dup:{compra_id[:8]}"
    if not store.registrar_compra_estoque(chave_registro, registro):
        return jsonify({
            "ok": False, "duplicada": True,
            "erro": "⚠️ Essa nota acabou de entrar. Nada foi somado de "
                    "novo.",
            "ja_existe": _resumo_compra(
                store.obter_compra_estoque(chave))}), 409

    atualizados, sem_imagem = [], []
    ordem_base = len(store.listar_produtos())
    for i, item in enumerate(planejados):
        if item["produto"] is not None:
            produto = item["produto"]
            produto["estoque"] = int(produto.get("estoque") or 0) \
                + item["quantidade_estoque"]
            produto["controlar_estoque"] = True
            if item["custo"] > 0:
                produto["custo"] = item["custo"]
            if item["preco_venda"] > 0:
                produto["preco"] = item["preco_venda"]
            # Código/EAN/NCM/fornecedor só preenchem o que está vazio:
            # o que o dono já cadastrou na mão continua mandando.
            if item["codigo"] and not produto.get("codigo"):
                produto["codigo"] = item["codigo"]
            if item["ean"] and not produto.get("ean"):
                produto["ean"] = item["ean"]
            if item["ncm"] and not produto.get("ncm"):
                produto["ncm"] = item["ncm"]
            if fornecedor and not produto.get("fornecedor"):
                produto["fornecedor"] = fornecedor[:80]
            novo = False
        else:
            produto = {
                "id": uuid.uuid4().hex[:12], "nome": item["nome"],
                "categoria": item["categoria"],
                # Sem preço digitado: nasce escondido do cardápio até o
                # dono definir o preço (nada de margem inventada).
                "preco": item["preco_venda"],
                "descricao": "", "alcoolico": item["alcoolico"],
                "imagem": "", "ativo": item["preco_venda"] > 0,
                "ordem": ordem_base + i, "criado_em": agora(),
                "estoque": item["quantidade_estoque"],
                "estoque_minimo": 6, "estoque_meta": 0,
                "fornecedor": fornecedor[:80], "fornecedor_whatsapp": "",
                "unidades_por_caixa": item["unidades_por_caixa"],
                "embalagem": "Unidade avulsa (sem caixa)"
                if item["unidades_por_caixa"] <= 1 else
                f"Caixa com {item['unidades_por_caixa']}",
                "controlar_estoque": True,
                "codigo": item["codigo"], "ean": item["ean"],
                "custo": item["custo"],
                "ncm": item["ncm"] or ncm_automatico(
                    item["nome"], item["categoria"]),
            }
            novo = True
        store.salvar_produto(produto)
        registro_item = {
            "produto_id": produto["id"], "nome": produto["nome"],
            "codigo": item["codigo"], "ean": item["ean"],
            "ncm": produto.get("ncm") or "", "unidade": item["unidade"],
            "quantidade_nota": item["quantidade_nota"],
            "quantidade_estoque": item["quantidade_estoque"],
            "custo": item["custo"], "total_item": item["total_item"],
            "preco_venda": produto["preco"], "novo": novo,
            "estoque_agora": produto["estoque"],
        }
        registro["itens"].append(registro_item)
        atualizados.append(registro_item)
        if not str(produto.get("imagem") or "").strip():
            sem_imagem.append({"id": produto["id"],
                               "nome": produto["nome"]})
    # Completa o registro guardado com os itens já aplicados.
    if store.db is not None:
        store.db.compras_estoque.update_one(
            {"chave": chave_registro}, {"$set": {"itens": registro["itens"]}})
    else:
        store._compras_estoque[chave_registro]["itens"] = registro["itens"]
    total_unidades = sum(a["quantidade_estoque"] for a in atualizados)
    return jsonify({
        "ok": True, "compra": _resumo_compra(registro),
        "atualizados": atualizados, "sem_imagem": sem_imagem,
        "cloudinary": cloudinary_config(),
        "mensagem": f"✅ Nota de entrada confirmada: "
                    f"{len(atualizados)} produto(s), {total_unidades} "
                    f"unidades somadas no estoque e custo atualizado.",
    })


@app.route("/api/dono/notas-entrada")
def api_dono_notas_entrada():
    """Últimas notas de entrada guardadas (sem o arquivo embutido)."""
    compras = []
    for registro in store.listar_compras_estoque(limite=100):
        if registro.get("tipo") != "nota_entrada":
            continue
        resumo = _resumo_compra(registro)
        resumo["itens"] = registro.get("itens") or []
        resumo["tem_arquivo"] = bool(registro.get("arquivo_conteudo_b64"))
        compras.append(resumo)
        if len(compras) >= 10:
            break
    return jsonify({"ok": True, "compras": compras})


@app.route("/api/dono/notas-entrada/<compra_id>/arquivo")
def api_dono_nota_entrada_arquivo(compra_id):
    """Baixa o XML/PDF guardado da compra (só dono logado)."""
    for registro in store.listar_compras_estoque(limite=1000):
        if registro.get("id") != compra_id \
                or registro.get("tipo") != "nota_entrada":
            continue
        try:
            conteudo = base64.b64decode(
                registro.get("arquivo_conteudo_b64") or "")
        except Exception:
            conteudo = b""
        if not conteudo:
            return erro("Arquivo dessa nota não está guardado.", 404)
        nome = re.sub(r"[^A-Za-z0-9._-]", "_",
                      registro.get("arquivo_nome") or "nota")
        return Response(
            conteudo,
            mimetype="application/pdf"
            if registro.get("arquivo_tipo") == "pdf"
            else "application/xml",
            headers={"Content-Disposition":
                     f'attachment; filename="{nome}"'})
    return erro("Nota de entrada não encontrada.", 404)


# --------------------------------------------------------------------------
# Relatório de vendas pra imprimir (A4 no navegador ou PDF)
# --------------------------------------------------------------------------
def _periodo_vendas(args):
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    def _parse(valor, padrao):
        try:
            return date.fromisoformat(str(valor))
        except (TypeError, ValueError):
            return padrao
    inicio = _parse(args.get("inicio"), hoje)
    fim = _parse(args.get("fim"), inicio)
    if fim < inicio:
        inicio, fim = fim, inicio
    return inicio, fim


def relatorio_vendas(inicio, fim):
    pedidos = store.listar_pedidos(limite=1000)
    pagas, canceladas = [], []
    for p in pedidos:
        pag = p.get("pagamento") or {}
        data_pago = _data_local(pag.get("confirmado_em") or p.get("criado_em"))
        if (p.get("status") in ("pago", "preparando", "entregue")
                and pag.get("status") == "confirmado"
                and data_pago and inicio <= data_pago <= fim):
            pagas.append(p)
        elif p.get("status") == "cancelado":
            data_canc = _data_local(p.get("atualizado_em")
                                    or p.get("criado_em"))
            if data_canc and inicio <= data_canc <= fim:
                canceladas.append(p)
    pagas.sort(key=lambda p: (p.get("pagamento") or {}).get("confirmado_em")
               or p.get("criado_em") or "")
    canceladas.sort(key=lambda p: p.get("criado_em") or "")
    def soma(lista, forma=None):
        return dinheiro(sum(float(p.get("total") or 0) for p in lista
                            if forma is None
                            or (p.get("pagamento") or {}).get("forma") == forma))
    return {
        "inicio": inicio.isoformat(), "fim": fim.isoformat(),
        "nome_boteco": store.obter_config().get("nome_boteco"),
        "vendas": pagas, "canceladas": canceladas,
        "totais": {
            "pix": soma(pagas, "pix"),
            "cartao": dinheiro(soma(pagas, "cartao_credito")
                               + soma(pagas, "cartao_debito")),
            "geral": soma(pagas),
            "taxas_cartao": dinheiro(sum(
                float((p.get("pagamento") or {}).get("taxa_valor") or 0)
                for p in pagas)),
            "quantidade": len(pagas),
            "canceladas": len(canceladas),
            "valor_cancelado": soma(canceladas),
        },
    }


def _linha_venda(p):
    pag = p.get("pagamento") or {}
    forma = {"pix": "Pix", "cartao_credito": "Crédito",
             "cartao_debito": "Débito"}.get(pag.get("forma"), pag.get("forma"))
    if pag.get("forma") == "cartao_credito" and pag.get("parcelas"):
        forma += f" {pag['parcelas']}x"
    quando = pag.get("confirmado_em") or p.get("criado_em") or ""
    try:
        quando_txt = datetime.fromisoformat(
            str(quando).replace("Z", "+00:00")).astimezone(
            ZoneInfo("America/Sao_Paulo")).strftime("%d/%m %H:%M")
    except Exception:
        quando_txt = ""
    itens = ", ".join(f"{i['quantidade']}x {i['nome']}"
                      for i in p.get("itens") or [])
    return {"numero": p.get("numero"), "quando": quando_txt,
            "cliente": (p.get("cliente") or {}).get("nome", ""),
            "mesa": p.get("mesa") or "", "itens": itens, "forma": forma,
            "recebido": dinheiro(p.get("total") or 0),
            "taxa": dinheiro(pag.get("taxa_valor") or 0),
            "cliente_pagou": dinheiro(pag.get("total_cliente")
                                      or p.get("total") or 0),
            "status": p.get("status")}


@app.route("/api/dono/vendas")
def api_dono_vendas():
    inicio, fim = _periodo_vendas(request.args)
    rel = relatorio_vendas(inicio, fim)
    return jsonify({"ok": True, "inicio": rel["inicio"], "fim": rel["fim"],
                    "nome_boteco": rel["nome_boteco"],
                    "vendas": [_linha_venda(p) for p in rel["vendas"]],
                    "canceladas": [_linha_venda(p)
                                   for p in rel["canceladas"]],
                    "totais": rel["totais"]})


@app.route("/dono/vendas")
def tela_vendas_imprimir():
    inicio, fim = _periodo_vendas(request.args)
    rel = relatorio_vendas(inicio, fim)
    return render_template(
        "vendas.html", rel=rel,
        vendas=[_linha_venda(p) for p in rel["vendas"]],
        canceladas=[_linha_venda(p) for p in rel["canceladas"]])


def _pdf_texto(texto):
    return (str(texto).encode("latin-1", "replace")
            .decode("latin-1").replace("\\", "\\\\")
            .replace("(", "\\(").replace(")", "\\)"))


def gerar_pdf_vendas(rel):
    """PDF simples A4, sem pacote extra: linhas de texto paginadas."""
    def brl(v):
        return "R$ " + f"{float(v):.2f}".replace(".", ",")
    linhas = [f"Vendas - {rel['nome_boteco']}",
              f"Periodo: {rel['inicio']} a {rel['fim']}", ""]
    for p in rel["vendas"]:
        l = _linha_venda(p)
        linhas.append(f"#{l['numero']} {l['quando']} {l['cliente']}"
                      f"{' - ' + l['mesa'] if l['mesa'] else ''} - {l['forma']}"
                      f" - recebido {brl(l['recebido'])}"
                      + (f" (taxa {brl(l['taxa'])}, cliente pagou "
                         f"{brl(l['cliente_pagou'])})" if l["taxa"] else "")
                      + f" - {l['status']}")
        linhas.append(f"   {l['itens']}")
    t = rel["totais"]
    linhas += ["", f"Total Pix: {brl(t['pix'])}",
               f"Total cartao (recebido): {brl(t['cartao'])}",
               f"Taxas do cartao pagas pelos clientes: {brl(t['taxas_cartao'])}",
               f"TOTAL RECEBIDO: {brl(t['geral'])} em {t['quantidade']} venda(s)",
               "", f"Canceladas (fora do total): {t['canceladas']} "
                   f"({brl(t['valor_cancelado'])})"]
    for p in rel["canceladas"]:
        l = _linha_venda(p)
        linhas.append(f"#{l['numero']} {l['quando']} {l['cliente']} - "
                      f"{l['forma']} - {brl(l['recebido'])} - cancelado")
    return gerar_pdf_texto(linhas)


def gerar_pdf_texto(linhas):
    """PDF simples A4, sem pacote extra: linhas de texto paginadas."""
    # quebra linhas longas
    quebradas = []
    for linha in linhas:
        while len(linha) > 105:
            corte = linha.rfind(" ", 0, 105)
            corte = corte if corte > 40 else 105
            quebradas.append(linha[:corte])
            linha = "   " + linha[corte:].strip()
        quebradas.append(linha)
    paginas = [quebradas[i:i + 48] for i in range(0, len(quebradas), 48)] or [[]]
    objetos = []
    def obj(corpo):
        objetos.append(corpo if isinstance(corpo, bytes)
                       else corpo.encode("latin-1", "replace"))
        return len(objetos)
    fonte = obj("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    ids_paginas = []
    for pagina in paginas:
        comandos = ["BT /F1 13 Tf 40 800 Td 15 TL"]
        for i, linha in enumerate(pagina):
            if i:
                comandos.append("T*")
            comandos.append(f"({_pdf_texto(linha)}) Tj")
        comandos.append("ET")
        fluxo = "\n".join(comandos).encode("latin-1", "replace")
        conteudo = obj(b"<< /Length " + str(len(fluxo)).encode()
                       + b" >>\nstream\n" + fluxo + b"\nendstream")
        ids_paginas.append((conteudo, None))
    # páginas referenciam o catálogo de páginas, criado depois: usa ids fixos
    total_objetos = 2 + len(paginas) * 2 + 1
    id_paginas = total_objetos
    ids = []
    for conteudo, _ in ids_paginas:
        ids.append(obj(f"<< /Type /Page /Parent {id_paginas} 0 R "
                       f"/MediaBox [0 0 595 842] /Contents {conteudo} 0 R "
                       f"/Resources << /Font << /F1 {fonte} 0 R >> >> >>"))
    obj(f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in ids)}] "
        f"/Count {len(ids)} >>")
    catalogo = obj(f"<< /Type /Catalog /Pages {id_paginas} 0 R >>")
    saida = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, corpo in enumerate(objetos, 1):
        offsets.append(len(saida))
        saida += f"{i} 0 obj\n".encode() + corpo + b"\nendobj\n"
    xref = len(saida)
    saida += f"xref\n0 {len(objetos) + 1}\n".encode()
    saida += b"0000000000 65535 f \n"
    for off in offsets:
        saida += f"{off:010d} 00000 n \n".encode()
    saida += (f"trailer\n<< /Size {len(objetos) + 1} /Root {catalogo} 0 R >>"
              f"\nstartxref\n{xref}\n%%EOF").encode()
    return bytes(saida)


@app.route("/dono/vendas.pdf")
def vendas_pdf():
    inicio, fim = _periodo_vendas(request.args)
    rel = relatorio_vendas(inicio, fim)
    nome = f"vendas-{rel['inicio']}-a-{rel['fim']}.pdf"
    return Response(gerar_pdf_vendas(rel), mimetype="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{nome}"'})


# --------------------------------------------------------------------------
# Webhook Mercado Pago — confirma cartão quando há URL pública HTTPS
# --------------------------------------------------------------------------
_MP_STATUS = {"approved": "pago", "pending": "aguardando_cartao",
              "in_process": "aguardando_cartao",
              "rejected": "aguardando_cartao",
              "cancelled": "cancelado", "refunded": "cancelado",
              "charged_back": "cancelado"}


@app.route("/webhook/mercadopago", methods=["POST"])
def webhook_mercadopago():
    """Nunca confia só no corpo: consulta o pagamento na API do MP."""
    dados = request.get_json(silent=True) or {}
    pagamento_id = ((dados.get("data") or {}).get("id") or dados.get("id")
                    or request.args.get("data.id") or request.args.get("id"))
    tipo = dados.get("type") or dados.get("topic") or request.args.get("type")
    if not pagamento_id or (tipo and tipo not in ("payment", "pagamento")):
        return jsonify({"ok": True, "ignorado": True}), 200
    cfg = store.obter_config()
    if not (cfg.get("mp_access_token") or "").strip():
        return jsonify({"ok": True, "ignorado": "sem token"}), 200
    try:
        status_http, pag = _mp_http("GET", f"/v1/payments/{pagamento_id}",
                                    cfg["mp_access_token"].strip())
    except Exception:
        return jsonify({"ok": False, "erro": "consulta falhou"}), 502
    if status_http != 200:
        return jsonify({"ok": True, "ignorado": f"HTTP {status_http}"}), 200
    pedido = garantir_codigo(store.obter_pedido(str(pag.get("external_reference") or "")))
    if not pedido:
        return jsonify({"ok": True, "ignorado": "pedido não encontrado"}), 200
    novo = _MP_STATUS.get(str(pag.get("status") or ""), "aguardando_cartao")
    ja_confirmado = bool(pedido["pagamento"].get("confirmado_em"))
    if pedido["status"] not in ("entregue", "preparando"):
        pedido["status"] = novo
    if novo == "pago":
        baixar_estoque_pedido(pedido)
    if novo == "cancelado":
        devolver_estoque_pedido(pedido)
    if novo == "pago" and not pedido["pagamento"].get("confirmado_em"):
        pedido["pagamento"]["confirmado_em"] = agora()
        pedido["pagamento"]["confirmado_por"] = "webhook_cartao"
    pedido["pagamento"].update({
        "status": "confirmado" if novo == "pago" else pag.get("status"),
        "payment_id": str(pag.get("id") or pagamento_id),
        "metodo_mp": pag.get("payment_method_id"),
        "parcelas_mp": pag.get("installments"),
        "valor_pago_mp": pag.get("transaction_amount"),
    })
    pedido["atualizado_em"] = agora()
    store.salvar_pedido(pedido)
    if novo == "pago" and not ja_confirmado:
        _notificar_push_async(notificar_pagamento_aprovado, pedido)
    return jsonify({"ok": True, "pedido": pedido["id"],
                    "status": pedido["status"]}), 200



# --------------------------------------------------------------------------
# Integração iFood (discreta: aba iFood no painel do dono, /dono/ifood).
# Credenciais só por ambiente; sem elas o resto funciona normalmente.
# --------------------------------------------------------------------------
try:
    from ifood_integracao import registrar_ifood as _registrar_ifood
    _registrar_ifood(app, store, sessao_dono_valida,
                     push_fn=enviar_push_dono, tema={'fundo':'#171310','card':'#241b12','borda':'#4a3820','texto':'#f5ead9'},
                     voltar_url="/dono", nome_loja="Bar do Zé")
except Exception as _erro_ifood:  # integração nunca derruba o cardápio
    print("Integração iFood não carregou:", _erro_ifood)



# ---------- venda/ativacao: 7 dias gratis + compra + anti-abuso ----------
def _lic_col(nome):
    try:
        store.garantir_conexao()
        return store.db[nome] if store.db is not None else None
    except Exception:
        return None
def _lic_ip():
    return (request.headers.get("X-Forwarded-For","").split(",")[0].strip()
            or request.remote_addr or "")
def _lic_hash(v):
    return hashlib.sha256(str(v or "").strip().lower().encode()).hexdigest()
def _licenca_atual():
    col=_lic_col("licenca")
    return col.find_one({"_id":"licenca"}) if col is not None else None
def _licenca_expirada():
    lic=_licenca_atual()
    return bool(lic and not lic.get("paga") and lic.get("valida_ate") is not None
                and time.time()>float(lic["valida_ate"]))

@app.before_request
def _licenca_bloqueio_caixa():
    if request.path in ("/caixa","/dono","/admin","/estoque") and _licenca_expirada():
        return Response("""<!DOCTYPE html><html lang=pt-BR><head><meta charset=UTF-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Teste encerrado</title></head>
<body style="font-family:system-ui;padding:24px;text-align:center">
<h1>Seu teste grátis de 7 dias acabou</h1>
<p>Para continuar usando o caixa, compre a ativação:</p>
<p><a href="/ativacao" style="font-size:20px;font-weight:800">Comprar ativação →</a></p>
</body></html>""", mimetype="text/html")

@app.route("/api/ativacao/gratis", methods=["POST"])
def api_ativacao_gratis_cardapio():
    dados=request.get_json(force=True,silent=True) or {}
    registro=str(dados.get("registro") or dados.get("whatsapp") or "").strip()
    aparelho=str(dados.get("device_id") or "").strip()
    if not registro:
        return jsonify({"ok":False,"erro":"Informe seu WhatsApp."}),400
    col=_lic_col("testes_gratis"); lic=_lic_col("licenca")
    if col is None or lic is None:
        return jsonify({"ok":False,"erro":"Banco indisponível agora."}),503
    ip=_lic_ip()
    ja=col.find_one({"$or":[{"ip":ip},{"registro_hash":_lic_hash(registro)}]
                     +([{"aparelho":aparelho}] if aparelho else [])})
    if ja:
        return jsonify({"ok":False,"free_acabou":True,
            "erro":"Seu uso grátis acabou. Para continuar, compre a ativação.",
            "comprar":"/ativacao"}),403
    chave="FREE-"+secrets.token_hex(8).upper(); valida_ate=time.time()+7*24*3600
    col.insert_one({"ip":ip,"aparelho":aparelho,"registro_hash":_lic_hash(registro),
                    "chave":chave,"criado_em":time.time(),"valida_ate":valida_ate})
    lic.update_one({"_id":"licenca"},{"$set":{"chave":chave,"tipo":"gratis7d",
        "paga":False,"valida_ate":valida_ate}},upsert=True)
    pac=_lic_col("pacotes")
    if pac is not None:
        pac.update_many({"ativacao_temporaria":True,"valida_ate":{"$lt":time.time()}},
            {"$set":{"status_pacote":"vencido_gratis","ativacao_temporaria":False}})
        pac.insert_one({"chave_ativacao":chave,"ativacao_temporaria":True,
            "tipo_ativacao":"gratis7d","status_pacote":"temporario_gratis",
            "registro":registro,"ip":ip,"aparelho":aparelho,
            "registro_hash":_lic_hash(registro),"criado_em":time.time(),
            "valida_ate":valida_ate})
    return jsonify({"ok":True,"chave":chave,"valida_ate":valida_ate,"dias":7})

@app.route("/api/ativacao/comprar", methods=["POST"])
def api_ativacao_comprar_cardapio():
    token=os.environ.get("ACCESS_TOKEN_LOJA","").strip()
    dados0=request.get_json(force=True,silent=True) or {}
    forma=dados0.get("forma") or "pix"
    preco=float(os.environ.get("PRECO_ATIVACAO_CARTAO" if forma=="cartao" else "PRECO_ATIVACAO","350" if forma=="cartao" else "250") or (350 if forma=="cartao" else 250))
    if not token:
        return jsonify({"ok":False,"erro":"Pagamento ainda não configurado (ACCESS_TOKEN_LOJA)."}),503
    dados=request.get_json(force=True,silent=True) or {}
    chave="ATIV-"+secrets.token_hex(8).upper()
    base=request.host_url.rstrip("/")
    pref={"items":[{"title":"Ativação cardápio digital","quantity":1,
                     "unit_price":preco,"currency_id":"BRL"}],
          "external_reference":chave,
          "back_urls":{"success":base+"/ativacao/sucesso?chave="+chave,
                       "failure":base+"/ativacao","pending":base+"/ativacao"},
          "auto_return":"approved"}
    req=urllib.request.Request("https://api.mercadopago.com/checkout/preferences",
        data=json.dumps(pref).encode(),method="POST",
        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=20) as r:
            resp=json.loads(r.read())
    except Exception as e:
        return jsonify({"ok":False,"erro":"Mercado Pago recusou: "+str(e)[:200]}),502
    col=_lic_col("ativacoes")
    if col is not None:
        col.insert_one({"chave":chave,"status":"pendente","preco":preco,
                        "criado_em":time.time()})
    return jsonify({"ok":True,"chave":chave,"link":resp.get("init_point")})

@app.route("/ativacao/sucesso")
def ativacao_sucesso_cardapio():
    chave=str(request.args.get("chave") or "").strip().upper()
    col=_lic_col("ativacoes"); lic=_lic_col("licenca")
    # confirma no Mercado Pago pelo external_reference antes de liberar
    token=os.environ.get("ACCESS_TOKEN_LOJA","").strip(); aprovado=False
    if token and chave:
        try:
            req=urllib.request.Request(
              "https://api.mercadopago.com/v1/payments/search?external_reference="+chave,
              headers={"Authorization":"Bearer "+token})
            with urllib.request.urlopen(req,timeout=20) as r:
                for pg in json.loads(r.read()).get("results",[]):
                    if pg.get("status")=="approved": aprovado=True
        except Exception:
            pass
    if aprovado and lic is not None:
        lic.update_one({"_id":"licenca"},{"$set":{"chave":chave,"tipo":"paga",
            "paga":True,"valida_ate":None}},upsert=True)
        if col is not None: col.update_one({"chave":chave},{"$set":{"status":"approved"}})
        return Response("<h1>✅ Ativação confirmada!</h1><p>Uso liberado sem prazo. <a href='/caixa'>Abrir o caixa</a></p>",mimetype="text/html")
    return Response("<h1>Pagamento ainda não confirmado</h1><p>Se já pagou, recarregue em instantes. <a href='/ativacao'>Voltar</a></p>",mimetype="text/html")

@app.route("/ativacao")
def ativacao_cardapio():
    return Response("""<!DOCTYPE html><html lang=pt-BR><head><meta charset=UTF-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Comprar ativação — Cardápio Digital</title>
<style>*{box-sizing:border-box}body{margin:0;background:#050208;color:#fff;font-family:system-ui;background-image:radial-gradient(600px 300px at 85% -5%,#7c1d9e55,transparent),radial-gradient(500px 260px at 0% 30%,#1d3a9e44,transparent)}
.wrap{max-width:760px;margin:0 auto;padding:34px 18px 44px}.topo h1{font-size:38px;line-height:1.05;margin:0;text-transform:uppercase}.rosa{color:#ff2ea6}.laranja{color:#ff7a1a}
.topo p{color:#cfc7e8;line-height:1.55}.planos{display:flex;gap:18px;margin-top:22px;overflow-x:auto;scroll-snap-type:x mandatory;padding:20px 4px 22px}
.plano{flex:0 0 86%;scroll-snap-align:center;background:#101014;border-radius:18px;padding:22px;border:1.5px solid}
.pix{border-color:#00e5a0;box-shadow:0 0 22px #00e5a055}.cartao{border-color:#ff7a1a;box-shadow:0 0 22px #ff7a1a55}
.plano h2{margin:0;letter-spacing:2px}.preco{font-size:44px;font-weight:900;margin:12px 0}.pix .preco{color:#00e5a0}.cartao .preco{color:#ff7a1a}
ul{line-height:1.9;color:#e6e1f5;padding-left:20px}button{width:100%;padding:17px;border:0;border-radius:14px;font-size:17px;font-weight:900;cursor:pointer}
.pix button{background:#00e5a0;color:#04150a}.cartao button{background:#ff7a1a;color:#1a0d00}
.gratis{width:100%;background:#22c55e;color:#04150a;margin:18px 0;box-shadow:0 0 18px #22c55e66}
input{width:100%;background:#0a0616;border:1px solid #3a2a5e;color:#fff;border-radius:12px;padding:15px;font-size:16px}
#msg{color:#ffb3b3;line-height:1.5}</style></head><body><div class=wrap>
<div class=topo><h1>Cardápio <span class=rosa>Digital</span><br><span class=laranja>completo</span></h1>
<p>Teste <b>7 dias grátis</b> ou compre a ativação sem prazo, chave na hora.</p></div>
<input id=reg placeholder="Seu WhatsApp">
<button class=gratis id=bf>🎁 Uso grátis 7 dias</button>
<div class=planos>
<div class="plano pix"><h2>⚡ PIX</h2><div class=preco>R$ 250,00</div><ul><li>✔ Ativação sem prazo</li><li>✔ Chave na hora</li><li>✔ Pagamento único</li></ul><button id=bp>COMPRAR AGORA</button></div>
<div class="plano cartao"><h2>💳 CARTÃO</h2><div class=preco>R$ 350,00</div><ul><li>✔ Em até 12x</li><li>✔ Ativação sem prazo</li><li>✔ Chave na hora</li></ul><button id=bc>COMPRAR AGORA</button></div>
</div><p id=msg></p><div id="portfolio" style="display:flex;gap:14px;align-items:center;background:linear-gradient(90deg,#150a24,#0a0616);border:1.5px solid #7c1d9e;border-radius:22px;padding:16px;margin-top:26px;box-shadow:0 0 22px #7c1d9e55">
<img id="ghFoto" src="https://github.com/ferraribilly.png" style="width:72px;height:72px;border-radius:50%;border:3px solid #ff2ea6">
<div style="flex:1;text-align:left">
<div id="ghNome" style="font-weight:900;font-size:18px">William Henrique</div>
<div style="color:#b9a8e8;font-size:14px">@ferraribilly · desenvolvedor do sistema</div>
<div id="ghInfo" style="color:#d8d2ea;font-size:14px;margin-top:4px"></div>
<a href="https://github.com/ferraribilly" target="_blank" style="color:#22c55e;font-weight:800;font-size:14px">Ver portfólio no GitHub →</a>
</div></div>
</div><script>
let dev=localStorage.getItem("aparelho_id");if(!dev){dev=Math.random().toString(36).slice(2)+Date.now();localStorage.setItem("aparelho_id",dev)}
const msg=document.getElementById("msg");
document.getElementById("bf").onclick=async()=>{const r=await(await fetch("/api/ativacao/gratis",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({registro:document.getElementById("reg").value,device_id:dev})})).json();
msg.textContent=r.ok?("Teste ativado por 7 dias! Chave: "+r.chave):(r.erro||"Erro.")};
async function comprar(forma){const r=await(await fetch("/api/ativacao/comprar",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({forma:forma})})).json();
if(r.ok&&r.link)location.href=r.link;else msg.textContent=r.erro||"Erro."}
document.getElementById("bp").onclick=()=>comprar("pix");
document.getElementById("bc").onclick=()=>comprar("cartao");
fetch("https://api.github.com/users/ferraribilly").then(r=>r.json()).then(u=>{
if(u.avatar_url)document.getElementById("ghFoto").src=u.avatar_url;
if(u.name)document.getElementById("ghNome").textContent=u.name;
document.getElementById("ghInfo").textContent=(u.public_repos||0)+" projetos públicos"+(u.location?" · "+u.location:"")+(u.bio?" · "+u.bio:"");
}).catch(()=>{});
</script></body></html>""",mimetype="text/html")

if __name__ == "__main__":
    porta = int(os.environ.get("PORT", "5000"))
    print(f"Boteco rodando em http://localhost:{porta} "
          f"(modo: {store.modo}) — tela do dono em /dono")
    app.run(host="0.0.0.0", port=porta, debug=False)
