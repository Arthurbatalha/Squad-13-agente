"""SIM-05. GLPI e encoder sintéticos, publicação e recuperação em disco."""
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPICollection
from src.rag.embeddings import EmbeddingService
from src.rag.local_index import LocalIndexStore
from src.rag.retrieval import build_published_retrieval
from src.rag.sync_runtime import build_case_sync_coordinator, LocalArticleSyncEngine, make_glpi_article_collector
from test.embedding_fakes import ModelSpy


class FixtureGLPI:
    def __init__(self):
        self.solutions = {1: "Restaurar VPN", 2: "Reiniciar DNS", 3: None}
        self.solution_ids = {1: 1, 2: 2}
        self.broken = False

    def get_by_id(self, path, i):
        return {"id": i, "status": 5, "is_deleted": False, "date_solve": "2026-01-01",
                "date_mod": "2026-01-01", "team": [], "name": "Falha técnica", "content": "Erro de rede"}

    def search_all(self, path):
        if path.endswith("/Timeline"):
            return self.get_timeline(int(path.split("/")[-2]))
        if path.endswith("/Article"):
            rows = [{"id": 4, "name": "Artigo", "content": "Rede técnica"}]
        else:
            rows = [self.get_by_id(path, i) for i in self.solutions]
        return GLPICollection(path, rows, total=len(rows), pages=1)

    def get_timeline(self, i):
        if self.broken:
            raise OSError("fixture")
        rows = [{"type": "Solution", "item": {"id": self.solution_ids[i], "content": self.solutions[i]}}] if self.solutions[i] else []
        return GLPICollection("/Timeline", rows, total=len(rows), pages=1)


def test_case_publication(tmp_path, monkeypatch):
    root = tmp_path / "index"
    glpi = FixtureGLPI()
    encoder = EmbeddingService(model=ModelSpy())
    runtime = build_case_sync_coordinator(root, lambda: glpi, encoder)
    sync = lambda: runtime.run("manual")
    def query():
        service = build_published_retrieval(AuthorizationService(glpi), encoder=encoder, index_dir=root)
        return service.retrieve("Rede", Principal.staff(13))
    first = sync()
    assert first.status == "published" and first.sources_total == 2
    assert {c["solution_id"] for c in query()["chunks"]} == {1, 2}
    glpi.solutions[1] = "Atualizar firmware"
    assert {c["source_id"] for c in query()["chunks"]} == {2}
    second = sync()
    assert second.active_generation != first.active_generation
    assert encoder.stats["document_texts"] == 3
    assert "Atualizar firmware" in query()["context"]
    glpi.solution_ids[1] = 99
    assert {c["source_id"] for c in query()["chunks"]} == {2}
    second = sync()
    assert {c["solution_id"] for c in query()["chunks"]} == {99, 2}
    assert encoder.stats["document_texts"] == 3
    glpi.solutions[1] = "senha: fixture-sensivel"
    assert sync().status == "failed"
    assert {c["source_id"] for c in query()["chunks"]} == {2}
    glpi.solutions[1] = None
    with monkeypatch.context() as m:
        def fail(*args):
            raise OSError("fixture")
        m.setattr(runtime.engine.store, "activate", fail)
        assert sync().status == "failed"
    assert runtime.engine.store.active_generation_id() == second.active_generation
    assert {c["source_id"] for c in query()["chunks"]} == {2}
    glpi.broken = True
    assert sync().status == "failed"
    article = LocalArticleSyncEngine(store=LocalIndexStore(root, "article"), encoder=encoder,
                                     collect_fn=make_glpi_article_collector(lambda: glpi))
    published = article.sync_articles(trigger="manual")
    result = query()
    assert result["collections"]["article"]["generation"] == published.active_generation
    assert result["collections"]["case"]["generation"] == second.active_generation
    assert {c["source_type"] for c in result["chunks"]} == {"article"}
    glpi.broken = False
    last = sync()
    assert last.status == "published" and last.sources_total == 1
    with LocalIndexStore(root, "case").open_active() as active:
        assert {c["source_id"] for c in active.corpus.chunks} == {2}
