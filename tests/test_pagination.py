import pytest

from tutorlink_common import Page, PageParams


async def test_defaults(anon_client):
    body = (await anon_client.get("/items")).json()
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total"] == 1000
    assert len(body["items"]) == 20
    assert body["items"][0] == {"id": 0}


async def test_offset_from_page(anon_client):
    body = (await anon_client.get("/items", params={"page": 3, "page_size": 10})).json()
    assert body["items"][0] == {"id": 20}
    assert (body["page"], body["page_size"]) == (3, 10)


async def test_max_page_size_allowed(anon_client):
    response = await anon_client.get("/items", params={"page_size": 100})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "params", [{"page": 0}, {"page_size": 0}, {"page_size": 101}, {"page": "x"}]
)
async def test_out_of_bounds_is_422(anon_client, params):
    response = await anon_client.get("/items", params=params)
    assert response.status_code == 422


def test_page_create_and_serialize():
    params = PageParams(page=2, page_size=5)
    page = Page[int].create([1, 2], total=7, params=params)
    assert page.model_dump() == {"items": [1, 2], "total": 7, "page": 2, "page_size": 5}
    assert params.offset == 5
    assert params.limit == 5
