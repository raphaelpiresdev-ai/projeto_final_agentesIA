from agent.graph import build_saas_graph

saas_graph = build_saas_graph()

# Gera os bytes da imagem PNG usando a API pública mermaid.ink
png_bytes = saas_graph.get_graph().draw_mermaid_png()

output_file = "grafo_saasagent.png"
with open(output_file, "wb") as f:
    f.write(png_bytes)

print(f"Diagrama salvo com sucesso em {output_file}")