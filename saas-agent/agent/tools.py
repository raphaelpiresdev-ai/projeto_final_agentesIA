import json
import os
import httpx
from langchain_core.tools import tool
from pydantic import BaseModel, Field

SAAS_API_URL = os.getenv("SAAS_API_BASE_URL", "http://localhost:8002")
LIMITE_MAXIMO_CREDITOS = 3000


def _format_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        detail = exc.response.text
        if status == 404:
            return f"Erro HTTP 404 (Não Encontrado): Recurso inexistente na API SaaS. Detalhe: {detail}"
        if status == 422:
            return f"Erro HTTP 422 (Dados Inválidos): Parâmetros rejeitados pelo contrato da API. Detalhe: {detail}"
        if status >= 500:
            return f"Erro HTTP {status} (Erro Interno do Servidor): Falha na API SaaS. Detalhe: {detail}"
        return f"Erro HTTP {status} na API SaaS: {detail}"
    if isinstance(exc, httpx.TimeoutException):
        return "Erro de Timeout: A API SaaS excedeu o tempo limite de resposta (10s)."
    return f"Erro de conexão com a API SaaS: {str(exc)}"


class BuscarEmpresaInput(BaseModel):
    nome: str = Field(
        ...,
        min_length=2,
        description="Nome fantasia ou termo de busca da empresa cliente.",
    )


@tool(args_schema=BuscarEmpresaInput)
def buscar_empresa(nome: str) -> str:
    """Busca empresas cadastradas pelo nome fantasia (GET /empresas?nome=...) para obter empresa_id, nome fantasia e CNPJ."""
    try:
        with httpx.Client(base_url=SAAS_API_URL, timeout=10.0) as client:
            response = client.get("/empresas", params={"nome": nome.strip()})
            response.raise_for_status()
            empresas = response.json()
            if not empresas:
                return f"RESULTADO_VAZIO: Nenhuma empresa encontrada para '{nome}'."
            payload = json.dumps(empresas, ensure_ascii=False)
            if len(empresas) > 1:
                return f"AMBIGUIDADE_DETECTADA: {payload}"
            return f"EMPRESAS_ENCONTRADAS: {payload}"
    except Exception as exc:
        return _format_http_error(exc)


class ConsultarAssinaturaInput(BaseModel):
    empresa_id: int = Field(
        ...,
        gt=0,
        description="ID numérico positivo da empresa cliente.",
    )


@tool(args_schema=ConsultarAssinaturaInput)
def consultar_assinatura(empresa_id: int) -> str:
    """Consulta a assinatura vigente da empresa (GET /assinaturas/{empresa_id}), retornando assinatura_id, plano, status e saldo de créditos."""
    try:
        with httpx.Client(base_url=SAAS_API_URL, timeout=10.0) as client:
            response = client.get(f"/assinaturas/{empresa_id}")
            response.raise_for_status()
            payload = json.dumps(response.json(), ensure_ascii=False)
            return f"ASSINATURA_ENCONTRADA: {payload}"
    except Exception as exc:
        return _format_http_error(exc)


class IncluirCreditosInput(BaseModel):
    assinatura_id: int = Field(
        ...,
        gt=0,
        description="ID numérico positivo da assinatura da empresa.",
    )
    quantidade: int = Field(
        ...,
        gt=0,
        le=LIMITE_MAXIMO_CREDITOS,
        description="Quantidade inteira positiva de créditos extras de API (máximo permitido: 3000 por operação).",
    )
    motivo: str = Field(
        ...,
        min_length=5,
        description="Motivo operacional da concessão de créditos para registro em auditoria.",
    )


@tool(args_schema=IncluirCreditosInput)
def incluir_creditos(assinatura_id: int, quantidade: int, motivo: str) -> str:
    """Inclui créditos extras de API em uma assinatura ATIVA (POST /assinaturas/{assinatura_id}/creditos). Limite máximo: 3000 créditos."""
    if quantidade <= 0:
        return "VALIDACAO_RECUSADA: A quantidade de créditos deve ser estritamente maior que zero."
    if quantidade > LIMITE_MAXIMO_CREDITOS:
        return (
            f"VALIDACAO_RECUSADA: A quantidade solicitada ({quantidade}) excede o teto operacional "
            f"de {LIMITE_MAXIMO_CREDITOS} créditos por operação."
        )

    try:
        with httpx.Client(base_url=SAAS_API_URL, timeout=10.0) as client:
            response = client.post(
                f"/assinaturas/{assinatura_id}/creditos",
                json={"quantidade": quantidade, "motivo": motivo.strip()},
            )
            response.raise_for_status()
            payload = json.dumps(response.json(), ensure_ascii=False)
            return f"CREDITOS_INCLUIDOS_SUCESSO: {payload}"
    except Exception as exc:
        return _format_http_error(exc)


SAAS_TOOLS = [
    buscar_empresa,
    consultar_assinatura,
    incluir_creditos,
]