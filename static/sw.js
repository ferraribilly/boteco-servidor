// Service worker do Bar do Zé — só notificação push do dono.
// Sem cache de páginas de propósito: painel/cardápio sempre vêm do
// servidor, nunca uma tela velha guardada no aparelho.
self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

// Handler vazio: não intercepta nada (rede direto), só cumpre o
// requisito de instalável do PWA em alguns navegadores.
self.addEventListener("fetch", function () {});

self.addEventListener("push", function (event) {
  var dados = {};
  try {
    dados = event.data ? event.data.json() : {};
  } catch (e) {
    dados = { title: "Bar do Zé", body: event.data ? event.data.text() : "" };
  }
  var titulo = dados.title || "🍺 Bar do Zé";
  var opcoes = {
    body: dados.body || "Tem novidade no painel do dono.",
    icon: "/static/img/icon-192.png",
    badge: "/static/img/icon-192.png",
    tag: dados.tag || "bar-do-ze",
    renotify: true,
    vibrate: [200, 100, 200],
    data: { url: dados.url || "/dono" }
  };
  event.waitUntil(self.registration.showNotification(titulo, opcoes));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var destino = (event.notification.data && event.notification.data.url)
    || "/dono";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true })
      .then(function (janelas) {
        for (var i = 0; i < janelas.length; i++) {
          var janela = janelas[i];
          if ("focus" in janela) {
            if ("navigate" in janela) {
              return janela.navigate(destino).then(function (j) {
                return (j || janela).focus();
              }).catch(function () { return janela.focus(); });
            }
            return janela.focus();
          }
        }
        if (self.clients.openWindow) return self.clients.openWindow(destino);
      })
  );
});
