"""Document parsing settings exposed to administrators."""


def test_document_parsing_lists_only_builtin_parser(admin):
    response = admin.get("/api/settings/document-parsing")

    assert response.status_code == 200
    payload = response.json()
    assert payload["engine"] == "text_only"
    assert payload["engines"] == {"text_only": {}}
    assert [entry["id"] for entry in payload["available_engines"]] == ["text_only"]
    assert payload["readiness"]["text_only"]["ready"] is True
    assert not {
        "mineru",
        "docling",
        "installable",
        "model_downloadable",
        "image_description_model",
        "image_caption",
    } & payload.keys()
