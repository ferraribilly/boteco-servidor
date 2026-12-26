"""Popula o MongoDB com os produtos de exemplo (só se estiver vazio).

Banco que já tem produtos: o próprio app adiciona uma única vez as marcas
novas que faltam, sem apagar o que o dono já cadastrou (ver README).

Uso: configure MONGO_URI no .env e rode  python seed.py
Sem MONGO_URI, o app já sobe em demonstração com os mesmos produtos.
"""
from app import store, produtos_semente

if __name__ == "__main__":
    if store.modo != "mongodb":
        print("Sem MongoDB configurado (modo demonstração): nada a semear, "
              "o app já mostra os produtos de exemplo.")
    elif store.listar_produtos():
        print("Banco já tem produtos — nada foi alterado.")
    else:
        for produto in produtos_semente():
            store.salvar_produto(produto)
        print(f"{len(produtos_semente())} produtos de exemplo criados.")
