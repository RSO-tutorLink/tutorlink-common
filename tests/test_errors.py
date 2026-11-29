from fastapi import HTTPException

from tutorlink_common import ErrorResponse, error_responses


async def test_app_error_shape(anon_client):
    response = await anon_client.get("/items/404")
    assert response.status_code == 404
    assert response.json() == {"detail": "Element ne obstaja.", "code": "ITEM_NOT_FOUND"}


async def test_unknown_route_uses_error_shape(anon_client):
    response = await anon_client.get("/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "Vir ne obstaja.", "code": "NOT_FOUND"}


async def test_method_not_allowed_shape(anon_client):
    response = await anon_client.post("/items/1")
    assert response.status_code == 405
    assert response.json()["code"] == "METHOD_NOT_ALLOWED"


async def test_validation_error_keeps_fastapi_shape(anon_client):
    response = await anon_client.get("/items/not-a-number")
    assert response.status_code == 422
    body = response.json()
    assert isinstance(body["detail"], list)
    assert "code" not in body


async def test_unhandled_exception_is_500(anon_client):
    response = await anon_client.get("/boom")
    assert response.status_code == 500
    assert response.json() == {"detail": "Notranja napaka strežnika.", "code": "INTERNAL_ERROR"}


async def test_http_exception_custom_detail_is_kept(app, anon_client):
    @app.get("/teapot")
    async def teapot() -> None:
        raise HTTPException(status_code=418, detail="Čajnik.")

    response = await anon_client.get("/teapot")
    assert response.status_code == 418
    assert response.json() == {"detail": "Čajnik.", "code": "HTTP_ERROR"}


def test_error_responses_builds_examples():
    responses = error_responses(
        {409: [("SLOT_TAKEN", "Termin je že zaseden."), ("INVALID_STATE", "Napačno stanje.")]}
    )
    entry = responses[409]
    assert entry["model"] is ErrorResponse
    examples = entry["content"]["application/json"]["examples"]
    assert examples["SLOT_TAKEN"]["value"] == {
        "detail": "Termin je že zaseden.",
        "code": "SLOT_TAKEN",
    }
    assert set(examples) == {"SLOT_TAKEN", "INVALID_STATE"}


async def test_error_responses_in_openapi(anon_client):
    schema = (await anon_client.get("/openapi.json")).json()
    responses = schema["paths"]["/items/{item_id}"]["get"]["responses"]
    examples_409 = responses["409"]["content"]["application/json"]["examples"]
    assert set(examples_409) == {"SLOT_TAKEN", "INVALID_STATE"}
    assert responses["404"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ErrorResponse"
    )
    error_schema = schema["components"]["schemas"]["ErrorResponse"]
    assert error_schema["examples"][0]["code"] == "SLOT_TAKEN"
