# 🍺 Bar do Zé (boteco) — cardápio com Pix direto e cartão com taxa incluída

Cardápio simples pra barzinho/boteco, feito pro dono que hoje só aceita Pix
passando a chave e não quer maquininha:

- **Cliente** escaneia o QR da mesa, escolhe cerveja/porção/petisco, coloca
  nome e telefone e paga.
- **Pix**: cai **direto na chave do dono, sem taxa**, com QR Code e copia e
  cola já no valor certinho do pedido. O dono confere no banco dele e aperta
  **“Confirmar Pix recebido”** na tela dele.
- **Cartão** (crédito/débito pelo Mercado Pago): pra quem quiser pagar no
  cartão. A **taxa da operadora entra no valor que o cliente paga**, então o
  dono recebe o valor cheio do pedido. O cliente vê a taxa antes de pagar e
  pode escolher o Pix sem taxa se preferir.
- **Bebida alcoólica** exige confirmação de maioridade (+18) e o dono pode
  pedir documento na entrega.
- **🧾 Minhas compras**: cada compra fica salva no **localStorage do aparelho
  do cliente** (últimas 50), sem consumir banco de dados. Ele vê o histórico,
  o total gasto naquele aparelho, o código e o status, e pode **pedir de novo**
  com um toque. O histórico é só daquele navegador: some se limpar os dados
  do navegador ou trocar de celular. Nome/telefone do registro básico também
  ficam salvos no aparelho pra próxima compra.

## Como rodar

```bash
pip install -r requirements.txt
python app.py
```

- Cardápio do cliente: `http://localhost:5000/` (aberto, sem login)
- Tela do dono: `http://localhost:5000/dono` (pedidos, estoque, produtos
  e ajustes — **protegida por senha**, ver abaixo)

Sem banco configurado, sobe em **modo demonstração** (produtos de exemplo;
pedidos/produtos somem ao reiniciar) — ótimo pra mostrar pro dono antes de
fechar. O **registro do dono (senha) e o cadastro da empresa/config** ficam
guardados em arquivo local (`dados-locais.json`, ao lado do `app.py`): reiniciar
o processo **não** volta pra tela de criar registro — existe dono, abre o
login. Esse arquivo tem dado sensível (hash da senha, config): não compartilhe
nem mande junto no zip. No **Render o disco é temporário** (reiniciar/republicar
apaga o arquivo), então produção lá continua precisando do `MONGO_URI` abaixo.

Pra guardar de verdade, crie um MongoDB (ex.: Atlas gratuito), copie
`.env.example` para `.env` e preencha `MONGO_URI`. Rode `python seed.py`
uma vez pra criar os produtos de exemplo no banco.

## 🔒 Login do dono (primeiro acesso)

A tela do dono (`/dono`) é protegida por **senha do dono**. O cardápio do
cliente, as mesas, “Minhas compras” e o pagamento continuam abertos, sem
login.

1. **Primeiro acesso:** abra `/dono`, faça o **cadastro da empresa**
   (CNPJ com botão **🔎 Buscar**, ver abaixo — ou tudo na mão) e **crie
   a senha do dono** (mínimo 6 caracteres, digitando duas vezes), tudo
   na mesma tela inicial. Faça isso **logo depois de instalar**,
   antes de divulgar o endereço: quem abrir essa tela primeiro é quem cria
   a senha. A senha fica guardada só como código embaralhado
   (hash seguro) — nunca em texto puro. Na mesma tela tem a alternância
   **📝 Criar registro / 🔓 Já tenho registro**: quem já fez o registro
   entra pelo login ali mesmo, sem criar de novo.
2. **Entrar depois:** digite a senha em `/dono` (com registro criado, a
   tela abre direto no login). O login fica guardado
   naquele aparelho por **30 dias**; o botão **🚪 Sair** encerra na hora.
   Sem login, ninguém vê pedido, estoque, chave Pix nem credencial.
3. **Trocar a senha:** tela do dono → ⚙️ Ajustes → “🔒 Senha do dono”,
   conferindo a senha atual. Ao trocar, os outros aparelhos logados são
   desconectados.
4. **Esqueci a senha:** no Render (ou no `.env`), defina a variável de
   ambiente **`DONO_SENHA_REDEFINIR`** com uma senha nova e **reinicie o
   serviço**. Ela vira a senha do dono e derruba as sessões abertas. Entre
   com ela, troque a senha em Ajustes e **apague a variável** — se ela
   ficar, todo reinício volta a senha pra esse valor.

## 🔔 Notificações push pro dono (pedido novo / pagamento aprovado)

Na aba **📋 Pedidos**, embaixo do aviso sonoro, tem o botão discreto
**“Ativar notificações neste aparelho”**. Ativado, o dono recebe
notificação no aparelho — **mesmo com o painel fechado** — quando:

- **entra pedido novo** (mesa/balcão + valor), e
- **o pagamento no cartão é aprovado** pelo aviso do Mercado Pago
  (webhook). Pix direto não confirma sozinho, então não tem push de
  “Pix aprovado” — quem confirma o Pix continua sendo o dono no banco.

Tocar na notificação abre a tela do dono. Dá pra **desativar** no mesmo
botão, aparelho por aparelho. A permissão do navegador só é pedida
quando o dono toca em ativar.

**Configurar no servidor (uma vez só):** as chaves VAPID ficam **só em
variável de ambiente** — nunca no código, no zip nem na tela:

1. Gere o par de chaves fora do servidor:
   `pip install pywebpush` e depois
   `python -c "from py_vapid import Vapid02,b64urlencode;from cryptography.hazmat.primitives import serialization;v=Vapid02();v.generate_keys();print('VAPID_PUBLIC_KEY='+b64urlencode(v.public_key.public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)));print('VAPID_PRIVATE_KEY='+b64urlencode(v.private_key.private_numbers().private_value.to_bytes(32,'big')))"`
2. No **Render**: serviço → **Environment** → **Add Environment
   Variable** → crie `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` (a privada
   é segredo: não compartilhe) e `VAPID_SUBJECT` com um contato seu,
   ex.: `mailto:seu@email.com`. Salve (o serviço reinicia sozinho).
3. Abra `/dono` no aparelho do dono e toque em **Ativar notificações
   neste aparelho** → permita no navegador.

Sem as três variáveis, o botão avisa que falta configurar e **nada
quebra** (pedidos, Pix, caixa e estoque seguem iguais).

**Limites honestos:**

- Precisa de **HTTPS** (o endereço do Render já é). Em `localhost`
  também funciona pra testar.
- A ativação é **por aparelho/navegador**: trocou de celular ou limpou
  o navegador, ativa de novo. Assinatura expirada é apagada sozinha.
- **iPhone/iPad:** só funciona com o sistema **instalado na tela de
  início** (Compartilhar → Adicionar à Tela de Início) e ativando por
  dentro do app instalado — no Safari solto a Apple não libera push.
- **Som e vibração são do aparelho** (configuração de notificação,
  modo silencioso/não perturbe): o sistema pede vibração, mas quem
  manda é o celular.
- Push depende do serviço de notificação do navegador (Google/Apple/
  Mozilla): pode atrasar alguns segundos; não substitui olhar o painel.

## Primeiros ajustes (tela do dono → ⚙️ Ajustes)

Os Ajustes são separados em blocos, cada um com seu botão de salvar —
salvar um **não apaga** o outro:

1. **🍺 Seu boteco:** nome, frase de abertura e WhatsApp. (O cadastro
   da empresa — CNPJ, endereço, cidade/UF, e-mail — é feito no
   primeiro acesso, junto com a criação da senha; salvar aqui não
   apaga esse cadastro.)
2. **💚 Pix direto na sua conta** (bloco verde): chave Pix do dono, nome
   igual está no banco e cidade. É só o Pix da chave dele, sem Mercado
   Pago misturado. Sem isso o Pix não aparece pro cliente.
3. **💳 Cartão pelo Mercado Pago** (bloco azul): ativar/desativar cartão,
   credencial mascarada, taxas, testar credencial e os endereços de
   webhook/retorno pra copiar. Separado do Pix.
4. **Produtos**: aba 🍺 Produtos — adicionar, mudar preço, esconder, excluir.
   Marque “bebida alcoólica (+18)” nas bebidas.
5. **Cartões de mesa com QR Code**: em Ajustes, informe quantas mesas tem o
   bar e baixe a **imagem do cartão** (10x15 cm, papel foto) ou imprima em
   folha A4, uma mesa ou todas. Cole na mesa: o cliente abre o cardápio já
   naquela mesa e ela aparece ativa na tela do dono.

## 🔎 Preencher o cadastro pelo CNPJ (ReceitaWS)

No **primeiro acesso** (a tela inicial de **criar a senha do dono**),
digite o **CNPJ da loja** e aperte **🔎 Buscar**: nome (fantasia ou
razão social), endereço, cidade/UF e e-mail preenchem sozinhos, e um
resuminho discreto mostra razão social, situação cadastral, Simples
Nacional/SIMEI, atividade principal, CEP e a data dos dados. WhatsApp
e nome/cidade do Pix só preenchem se estiverem vazios. **Confira e
corrija o que quiser: o que ficar na tela é o que salva** (o manual
manda), e só salva quando você confirma criando a senha — buscar não
salva nada sozinho. Sem CNPJ ou se a consulta falhar (limite, demora,
não encontrado), preencha na mão ou crie só a senha do mesmo jeito —
nada trava a criação da senha. A consulta valida os dígitos
verificadores do CNPJ e guarda o resultado em cache por 24 horas pra
não gastar consulta à toa. Depois que a senha já existe, a consulta
volta a exigir login do dono.

- **Sem token:** usa a consulta **pública gratuita** da ReceitaWS
  (limite baixo, poucas por minuto, só dados em cache deles).
- **Com token comercial:** crie a variável de ambiente
  **`RECEITAWS_TOKEN`** com o token do plano pago — no **Render**:
  serviço → **Environment** → **Add Environment Variable** →
  nome `RECEITAWS_TOKEN`, valor = seu token → salvar (o serviço
  reinicia sozinho). Aí a consulta pede dado de no máximo 30 dias.
  O token fica **só no ambiente do servidor**: nunca no código, no zip
  nem na tela do dono.

## 📱 QR Code permanente da mesa, mesa ativa e cartão pra imprimir

Cada mesa tem um endereço **permanente**: `/mesa/1`, `/mesa/2`, `/mesa/3`...
O QR Code do cartão aponta pra esse endereço e **não expira**. Ao escanear:

- O cardápio abre já identificado — **“📍 Você está na Mesa 1”** — e o pedido
  nasce com a mesa preenchida (campo travado pra não trocar de mesa).
- Na aba **📋 Pedidos** da tela do dono, o bloco **“📍 Mesas no bar”** mostra
  cada mesa **🟢 ATIVA / CONECTADA** ou **⚪ Inativa**, em tempo real
  (atualiza a cada 5 segundos). Mostra quantos aparelhos estão conectados
  naquela mesa, há quanto tempo entrou, a última entrada das inativas e se
  tem pedido aguardando pagamento ou pago pra entregar. Assim o dono sabe
  que o cliente daquela mesa já está ali e pode comprar — e fica de olho.
- A presença é simples: enquanto o cardápio estiver aberto, o aparelho manda
  um sinal a cada 15 segundos. Fechou a página ou ficou **3 minutos** sem
  sinal, a mesa volta a ficar inativa sozinha. Não rastreia localização nem
  dado pessoal: é só mesa + sessão do aparelho.

**Baixar a imagem do cartão (papel foto):** tela do dono → **⚙️ Ajustes** →
“Cartões de mesa com QR Code”:

1. Informe **quantas mesas** tem o bar, confira o rodapé e salve os ajustes.
2. Escolha a mesa e o formato: **PNG** (melhor qualidade, recomendado) ou
   **JPG** (arquivo menor).
3. **🖼️ Baixar imagem do cartão**: baixa a **imagem pronta** do cartão em
   **10x15 cm, alta resolução (300 dpi)** — fundo de boteco, nome do bar em
   textão, **Mesa X**, QR grande no meio, “No Pix não tem taxa” e o rodapé
   de marketing. É imagem mesmo, **não é página nem PDF**: dá pra imprimir
   em **papel foto** (escolha o tamanho 10x15 na impressora/gráfica), mandar
   pelo WhatsApp pra gráfica ou guardar no celular.
4. **🖼️ Baixar todas as mesas (ZIP)**: baixa um arquivo ZIP com uma imagem
   por mesa (ex.: `bar-do-ze-mesa-1.png`, `bar-do-ze-mesa-2.png`...).
5. **🖨️ Imprimir a imagem**: abre **só a imagem** do cartão no navegador;
   aperte **Ctrl+P** pra imprimir ela direto.

**Imprimir em folha A4 (opção antiga, continua funcionando):** escolha o
tamanho — **pequeno** (4 cartões recortáveis por folha), **médio** (2 por
folha) ou **grande** (1 por folha) — e aperte **🖨️ Imprimir esta mesa em
folha A4** ou **🖨️ Imprimir todas em folha A4**. Sai **só o cartão
personalizado**, nunca a página do painel.

No rodapé do cartão vai o marketing: *“Tenha seu cardápio digital com a
nossa empresa. Chame pelo WhatsApp: 27 99803-1796”*. Nome da empresa e
WhatsApp são **editáveis nos Ajustes** (já vem com esse número). Quem vê
o cartão no bar e quiser contratar chama direto pelo WhatsApp.

⚠️ O QR guarda o endereço do sistema no momento em que a imagem é gerada
(o endereço público HTTPS configurado, ou o endereço atual se ainda não
tiver um). Baixe/imprima já com o endereço definitivo: se o endereço mudar
depois, baixe as imagens de novo.

## Como funciona a taxa do cartão

O dono não paga a taxa: ela é **incluída no valor do cliente** (gross-up):

```
valor que o cliente paga = valor do pedido ÷ (1 − taxa ÷ 100)
```

Exemplo: pedido de R$ 100,00 com taxa de crédito de 4,99% →
cliente paga R$ 105,26; o Mercado Pago desconta a taxa e o dono recebe
os R$ 100,00 do pedido. No Pix, o cliente paga só os R$ 100,00.

As taxas ficam no bloco azul **💳 Cartão pelo Mercado Pago** dos Ajustes
(débito, crédito à vista e extra por parcela)
e já vêm com valores de exemplo. ⚠️ **Confira as taxas na conta do Mercado
Pago do dono**: elas mudam conforme o número de parcelas e o prazo pra
receber. Se a taxa real for maior que a configurada, a diferença sai do
bolso do dono; se for menor, sobra um pouquinho pra ele.

## Ativar o cartão (Mercado Pago)

1. Na conta do dono no Mercado Pago Developers, crie uma aplicação e copie o
   **Access Token** (comece pelo de teste).
2. No bloco azul **💳 Cartão pelo Mercado Pago** dos Ajustes: cole o token,
   marque **“Aceitar cartão pelo Mercado Pago”**, clique em
   **Testar credencial** e aperte **Salvar Mercado Pago**. O token fica
   guardado no servidor e nunca volta inteiro pra tela (só mascarado).
3. Sem token ou com cartão desligado, o cliente vê “cartão indisponível” e
   o **Pix continua funcionando normal**.
4. Com o sistema hospedado em endereço público **HTTPS**, preencha esse
   endereço no bloco azul: aí o pagamento no cartão é confirmado **sozinho**
   (webhook). Os endereços de **webhook** e de **retorno** aparecem prontos
   no bloco, com botão **📋 Copiar**, pra colar no Mercado Pago se precisar.
   Sem HTTPS, o dono confere no app do Mercado Pago e confirma
   na tela de pedidos.

## Limitações honestas

- **Pix direto não confirma sozinho**: quem confirma é o dono, depois de ver
  o dinheiro no banco dele. É igual ele faz hoje, só que sem ditar chave e
  sem erro de valor.
- **Taxa real do Mercado Pago varia** por parcela/prazo — conferir na conta
  e ajustar em Ajustes.
- **Cartão precisa** da credencial do dono e, pra confirmação automática,
  hospedagem com HTTPS.
- **Senha do dono**: crie logo no primeiro acesso (quem abrir `/dono`
  primeiro cria a senha) e não compartilhe. A senha fica guardada só
  como hash (no MongoDB, ou no arquivo local `dados-locais.json` sem
  banco) e o login dura 30 dias por aparelho; reiniciar não volta pra
  tela de criar registro.
- Fotos das cervejas e refrigerantes de marca são fotos públicas do produto
  (fontes no fim deste README) e os preços/estoques são de exemplo — confira
  marca, preço e quantidade do seu bar e troque pelas fotos próprias quando
  puder, na aba Produtos (campo imagem) ou substituindo os arquivos em
  `static/img/`. As marcas pertencem aos seus donos.

## Fluxo anti-calote (pra não entregar sem receber)

Cada pedido nasce com um **código curto único** (ex.: `K7M2QX`) e um selo
bem grande na tela do dono:

- 🟡 **AGUARDANDO PIX / AGUARDANDO CARTÃO — NÃO ENTREGAR**
- 🟢 **PAGO NO PIX / PAGO NO CARTÃO** — pode preparar e entregar
- 👨‍🍳 **PREPARANDO**, 🎉 **ENTREGUE**, ❌ **CANCELADO**

**No Pix, passo a passo pro dono:**

1. O pedido cai na tela `/dono` com selo amarelo, nome do cliente, itens e
   o valor exato que tem que cair na conta.
2. O cliente paga e mostra a tela dele com o **código do pedido**.
3. O dono abre o aplicativo do banco e confere: **caiu o valor exato, do
   nome daquele cliente?** Print do cliente **não** é pagamento.
4. Na tela do dono, digita o código que o cliente mostrou, marca
   **“Vi esse dinheiro na minha conta”** e aperta o botão grande
   **“🟢 Recebi o Pix”**. Código de outro pedido não confirma este.
5. O selo fica verde nas duas telas, com a hora da confirmação registrada,
   e a tela do cliente vira **“🟢 PAGO — Mostre esta tela para o Zé no
   balcão”**, com código, nome, valor e itens. Só aí entrega.

Enquanto o dono não confirma, a tela do cliente fica amarela
**“Aguardando o Zé confirmar seu Pix”** e atualiza sozinha até ficar verde,
sem recarregar. A tela do cliente também abre direto em `/pedido/<id>`.

**No cartão:** o cliente paga no checkout do Mercado Pago e volta pra essa
mesma tela de sucesso. Com endereço público HTTPS, o webhook confirma
sozinho e o selo fica verde na tela do dono e na do cliente. Sem HTTPS, o
dono confere no aplicativo do Mercado Pago e confirma na tela dele.

A tela do dono mostra ainda **quantos pedidos aguardam**, **quanto já
recebeu hoje** e **quantos pedidos pagos hoje**, separa “pedidos para
atender” de “já entregues/encerrados de hoje” e avisa pedido novo com som
e vibração (se o dono ativar o aviso sonoro).

## 📦 Estoque por caixa (do jeito de bar)

Cerveja e refrigerante vêm em **caixa/engradado/fardo**, então o estoque
conta em **unidades** e o abastecimento é por caixa:

1. Tela do dono → aba **📦 Estoque**.
2. No produto, informe **quantas caixas entraram** e confira as
   **unidades por caixa**. Aperte **“📦 Entrar caixa(s)”**:
   2 caixas de 24 viram **48 unidades** no estoque.
3. Também dá pra somar/tirar **unidades avulsas** e **corrigir a contagem**
   quando conferir o freezer.

Quantidades de exemplo já cadastradas (**variam por marca/embalagem** —
confira na caixa que o fornecedor entrega e ajuste no produto):

| Embalagem | Exemplo |
|---|---|
| Lata de cerveja | caixa com 12 |
| Long neck | caixa com 24 |
| Garrafa 600 ml | engradado com 24 |
| Litrão | caixa com 12 |
| Refrigerante 2 L | fardo com 6 |
| Lata de refrigerante | caixa com 12 |

Como funciona sozinho:

- Pedido aguardando pagamento **reserva** as unidades (ninguém vende o que
  já está reservado).
- Pagamento confirmado (Pix confirmado pelo dono ou cartão pelo webhook)
  **baixa o estoque uma vez só**.
- Cancelou depois de pago e antes de entregar, **volta pro estoque**.
- Estoque no nível de aviso (padrão: 6 unidades, editável) mostra
  **⚠️ ESTOQUE BAIXO** pro dono e “últimas unidades” pro cliente.
- Zerou: aparece **❌ ESGOTADO** no cardápio e o sistema **recusa a venda**.
- Porção, dose e petisco vêm sem controle; ligue em Produtos/Estoque se quiser.

## 🛒 Lista de compra pro fornecedor

Na aba **📦 Estoque**, o botão grande **“🛒 Lista de compra”** monta sozinho
o que precisa comprar: todo produto controlado que **zerou ou baixou do
estoque mínimo**, já calculado em **caixas inteiras** (ex.: faltam 30 e a
caixa vem com 24 = comprar **2 caixas / 48 unidades**). Mostra quanto ainda
tem, a meta, quanto falta e quantas caixas comprar.

- **Meta de estoque:** até onde abastecer. Editável por produto (botão
  “⚙️ Mínimo, meta e fornecedor” na aba Estoque, ou ao adicionar produto).
  Meta **0 = automática**: estoque mínimo + 1 caixa, pra não comprar só o
  mínimo e já cair no alerta de novo.
- **Fornecedor por produto:** campo simples editável (ex.: “Distribuidora de
  bebidas”, “Mercado”), com WhatsApp opcional. A lista vem **agrupada por
  fornecedor** — quem não tem fornecedor cai no grupo “Sem fornecedor” — e
  dá pra filtrar e montar a lista de **um fornecedor só**. Cerveja e
  refrigerante já vêm com “Distribuidora de bebidas” de exemplo.
- **Mandar pro fornecedor:** botão **📋 Copiar lista** (texto pronto pra
  colar), **💬 WhatsApp do fornecedor** (abre a conversa com a lista
  preenchida, se o número estiver cadastrado), **🖨️ Imprimir lista** (folha
  A4 com quadradinho pra marcar), **⬇️ Baixar PDF** e **⬇️ Baixar texto**.
  O texto traz nome do bar, data, fornecedor e os itens em caixas/unidades.
- **Chegou a compra:** confira/ajuste as **caixas que chegaram** em cada
  item da lista e aperte **“✅ Chegou a compra: dar entrada no estoque”**.
  Soma tudo de uma vez, apertar duas vezes **não duplica**, e o item que
  ficar acima do mínimo **sai da lista** sozinho.

## 🧾 Nota de entrada — abastecer pela nota de compra (XML/PDF)

No **fim** da aba **📦 Estoque** (depois da lista de produtos, sem mudar
nada da tela que já existia), a caixa **“Nota de entrada (opcional)”**
lê a nota da compra pra não digitar produto por produto:

1. Envie o **XML da NF-e** (leitura certinha: fornecedor, chave, número,
   data e itens com código/EAN, NCM, quantidade, unidade e custo) ou o
   **PDF do DANFE** (o sistema extrai o texto e tenta os campos —
   **leitura de PDF sempre precisa de conferência**, as colunas podem
   embaralhar; PDF escaneado/foto não tem texto e é recusado com aviso).
2. **Conferência antes de gravar:** nada entra sem confirmar. Dá pra
   corrigir quantidade que entra em **unidades** (nota em caixa: 2 CX
   de 12 = 24, e o custo por unidade recalcula pelo total do item),
   custo, preço de venda e NCM; casar cada item com produto existente
   (sugerido por EAN, código do fornecedor ou nome — nome parecido vem
   marcado pra conferir) ou criar produto novo; desmarcar item que não
   entra; e adicionar item na mão se o PDF não separou os itens.
   Preço de venda **não é inventado**: produto novo sem preço digitado
   nasce **escondido do cardápio** até o dono definir o preço.
3. Ao confirmar: soma o estoque, atualiza o **custo de compra** (só o
   dono vê; nunca vai pro cardápio do cliente) e guarda a compra —
   fornecedor, chave/número, data, total, itens e o **arquivo da nota**
   no mesmo registro de compras do estoque, sem credencial nova. As
   últimas notas aparecem na própria caixa, com baixar o arquivo.
4. **Nota duplicada** (mesma chave da NF-e ou mesmo arquivo): avisa e
   não soma de novo; só entra outra vez se o dono marcar que é compra
   repetida de verdade. Arquivo inválido mostra erro claro. Tudo isso
   é só na tela do dono logado.
5. **Produto sem foto:** depois de confirmar, a tela pede a imagem de
   cada um. Com o Cloudinary configurado (**⚙️ Ajustes → 📷 Foto dos
   produtos**: só **cloud name + preset unsigned**, igual aos outros
   sistemas — nunca api_key/api_secret; ou variáveis
   `CLOUDINARY_CLOUD_NAME`/`CLOUDINARY_UPLOAD_PRESET` no servidor), a
   foto sobe direto do aparelho e já aparece no cardápio. Sem
   Cloudinary, dá pra colar o link da imagem. Dá pra **pular** e colocar
   a foto depois na aba **🍺 Produtos**.

## 🍺 Marcas de cerveja e refrigerantes

O cardápio já vem com marcas populares e foto do produto: Brahma, Skol,
Antarctica 600, Original 600, Heineken, Budweiser e Stella Artois;
Coca-Cola, Guaraná Antarctica, Fanta Laranja, Sprite e Pepsi em lata, mais
Coca-Cola 2 L e Guaraná Antarctica 2 L na categoria **Refrigerantes**.
Preço e estoque são exemplos: ajuste na aba Produtos/Estoque, esconda o que
o bar não vende e adicione as marcas dele.

**Atualizar sem perder o que já foi mexido:** ao subir esta versão num banco
que já tem produtos, o sistema adiciona **uma única vez** só as marcas novas
que faltam — não apaga nem altera produto, preço ou estoque já cadastrados,
e marca excluída pelo dono não volta. Em modo demonstração, os produtos de
exemplo já nascem completos.

## 🧾 Imprimir as vendas

Na tela do dono, aba **📋 Pedidos**, tem o bloco **“🧾 Vendas do bar”**:

- **🖨️ Imprimir vendas**: abre a folha A4 do dia (ou do período escolhido
  em “De/Até”) pra imprimir ou salvar em PDF pelo navegador.
- **⬇️ Baixar PDF das vendas**: baixa o PDF direto.

O relatório mostra número do pedido, hora, cliente, mesa, itens, forma de
pagamento, valor recebido, taxa do cartão quando houver e status, com
**totais separados de Pix, cartão e geral**. Só venda **paga** entra no
total; cancelada aparece separada, fora da conta.

## Fontes das fotos de marca

Fotos públicas do produto encontradas na web em 12/12/2026, reduzidas e
guardadas em `static/img/` (as marcas e embalagens pertencem aos seus
respectivos donos; são exemplos pra mostrar o cardápio — troque pelas fotos
do próprio bar quando puder):

- Brahma lata e Fanta lata: deliverydireto.com.br (cardápios de clientes)
- Skol lata: vidasemdieta.com.br
- Antarctica 600 e Original 600: catalogoambev.com.br (catálogo Ambev)
- Heineken long neck: festval.com
- Budweiser long neck: zedeliveryapp.store
- Stella Artois long neck: celeiromorrinhos.com.br
- Coca-Cola lata: ilhabela.tudoem.com.br
- Guaraná Antarctica lata: easymenu.net.br (Brasa Burger)
- Sprite lata: bigxhamburgueriasince2015.com.br
- Pepsi lata: recantolanches.pedeamigo.com.br
- Coca-Cola 2 L: swift.com.br
- Guaraná Antarctica 2 L: santaluzia.com.br

## Integração iFood

Aba discreta **iFood** no painel do dono (`/dono/ifood`), sem mudar as
telas existentes:

- **Conectar**: códigozinho de vínculo (o dono autoriza no Portal do
  Parceiro, sem entregar senha), escolha da loja, refresh automático do
  token e desconectar. `IFOOD_CLIENT_ID`/`IFOOD_CLIENT_SECRET` só por
  variável de ambiente; tokens só no servidor/banco.
- **Produtos**: traz catálogo/categorias/foto/preço/adicionais com
  conferência editável (estoque, custo, preço de venda, marcar/desmarcar,
  casar com produto existente) e cria/atualiza produto + estoque sem
  duplicar. Catálogo avançado: preço/status/código PDV, quantidade
  máxima vendável, itens vendáveis/bloqueados, versão.
- **Pedidos**: eventos a cada 30s com ACK depois de processar, detalhe,
  confirmar/preparando/pronto/despachar/cancelar com motivo, rastreio,
  baixa de estoque uma vez só por código PDV, devolução no cancelamento
  e push pro dono em pedido novo.
- **Loja**: status, pausas, horários, tempo de preparo, QR de check-in.
- **Financeiro**: vendas, repasse, pagamentos, ocorrências, recebíveis,
  benefícios e arquivo de conciliação do mês.
- **Avaliações** (listar/resumo/responder), **Promoções**, **Analytics**
  D-1, **entregador iFood** (Shipping), **logística** do entregador
  próprio, **picking** e **item de mercado** (só com módulo liberado).

Sem credencial ou sem homologação de um módulo, a tela mostra aviso
claro e o resto do cardápio continua funcionando. Produção exige
homologação da aplicação em cada módulo no iFood Developer.
