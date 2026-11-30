from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool

from .research_store import ResearchStore


def install_research_routes(app, owned_store, session, read_values, read_bytes):
    from .research_imports import ImportPreviews
    from .research_search import ResearchSearch
    previews = app.state.research_imports = ImportPreviews()
    searches = app.state.research_search = ResearchSearch(previews)

    def research(request, jid, mutation=False):
        store = owned_store(request, jid, mutation)
        actor = session(request)['user']['display_name']
        return ResearchStore(store, jid, actor, app.state.service.ensure_capacity, app.state.service.lock)

    @app.post('/api/jobs/{jid}/research/search')
    async def search(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await searches.search(store, await read_values(request))

    @app.post('/api/jobs/{jid}/research/imports/manual/preview')
    async def preview_manual(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(previews.manual, store, await read_values(request))

    @app.post('/api/jobs/{jid}/research/imports/ris/preview')
    async def preview_ris(jid: str, request: Request, encoding: str = 'auto'):
        import os
        store = await run_in_threadpool(research, request, jid, True)
        limit = int(os.environ.get('SITE_RIS_MAX_BYTES', str(2 * 1024 * 1024)))
        raw = await read_bytes(request, limit)
        return await run_in_threadpool(previews.ris, store, raw, encoding)

    @app.post('/api/jobs/{jid}/research/imports/commit')
    async def commit_import(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(previews.commit, store, await read_values(request))

    @app.get('/api/jobs/{jid}/research/locations')
    def locations(jid: str, request: Request):
        from .research_citations import ManuscriptResearch
        return ManuscriptResearch(research(request, jid)).view()

    @app.post('/api/jobs/{jid}/research/locations')
    async def manual_location(jid: str, request: Request):
        from .research_citations import ManuscriptResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ManuscriptResearch(store).manual, await read_values(request))

    @app.post('/api/jobs/{jid}/research/locations/{lid}/scope')
    async def location_scope(jid: str, lid: str, request: Request):
        from .research_citations import ManuscriptResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ManuscriptResearch(store).scope, lid, await read_values(request))

    @app.post('/api/jobs/{jid}/research/uses')
    async def create_use(jid: str, request: Request):
        from .research_citations import ManuscriptResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ManuscriptResearch(store).use, await read_values(request))

    @app.post('/api/jobs/{jid}/research/uses/{uid}')
    async def edit_use(jid: str, uid: str, request: Request):
        from .research_citations import ManuscriptResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ManuscriptResearch(store).use, await read_values(request), uid)

    @app.post('/api/jobs/{jid}/research/uses/{uid}/remove')
    async def remove_use(jid: str, uid: str, request: Request):
        from .research_citations import ManuscriptResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ManuscriptResearch(store).remove_use, uid, await read_values(request))

    @app.get('/api/jobs/{jid}/research/works/{wid}/uses')
    def reverse_uses(jid: str, wid: str, request: Request):
        from .research_citations import ManuscriptResearch
        return ManuscriptResearch(research(request, jid)).reverse(wid)

    @app.get('/api/jobs/{jid}/research/works/{wid}/updates')
    def publication_updates(jid: str, wid: str, request: Request):
        from .research_publications import PublicationResearch
        return PublicationResearch(research(request, jid)).view(wid)

    @app.post('/api/jobs/{jid}/research/works/{wid}/updates/refresh')
    async def refresh_publications(jid: str, wid: str, request: Request):
        from .research_publications import PublicationResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await PublicationResearch(store).refresh(wid, await read_values(request))

    @app.post('/api/jobs/{jid}/research/publication-actions')
    async def publication_action(jid: str, request: Request):
        from .research_publications import PublicationResearch
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(PublicationResearch(store).action, await read_values(request))

    @app.get('/api/jobs/{jid}/research/reports')
    def reports(jid: str, request: Request):
        from .research_reports import ResearchReports
        return ResearchReports(research(request, jid)).list()

    @app.post('/api/jobs/{jid}/research/reports')
    async def create_report(jid: str, request: Request):
        from .research_reports import ResearchReports
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(ResearchReports(store).create, await read_values(request))

    @app.get('/api/jobs/{jid}/research/reports/{rid}/{fmt}')
    def download_report(jid: str, rid: str, fmt: str, request: Request):
        from .research_reports import ResearchReports
        body, mime, name = ResearchReports(research(request, jid)).download(rid, fmt)
        return Response(body, media_type=mime, headers={'Content-Disposition': f'attachment; filename="{name}"', 'Cache-Control': 'no-store'})

    @app.post('/api/jobs/{jid}/research/works')
    async def create_work(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.work, await read_values(request))

    @app.post('/api/jobs/{jid}/research/works/{wid}')
    async def edit_work(jid: str, wid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.work, await read_values(request), wid)

    @app.post('/api/jobs/{jid}/research/works/{wid}/files')
    async def link_file(jid: str, wid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.link_file, wid, await read_values(request))

    @app.post('/api/jobs/{jid}/research/evidence/preview')
    async def preview_evidence(jid: str, request: Request):
        from .research_evidence import locate_candidates
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(locate_candidates, store.store, jid, await read_values(request))

    @app.post('/api/jobs/{jid}/research/evidence')
    async def create_evidence(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.evidence, await read_values(request))

    @app.post('/api/jobs/{jid}/research/evidence/{eid}')
    async def edit_evidence(jid: str, eid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.evidence, await read_values(request), eid)

    @app.post('/api/jobs/{jid}/research/relations')
    async def create_relation(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.relation, await read_values(request))

    @app.post('/api/jobs/{jid}/research/relations/{rid}')
    async def edit_relation(jid: str, rid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.relation, await read_values(request), rid)

    @app.post('/api/jobs/{jid}/research/relations/{rid}/remove')
    async def remove_relation(jid: str, rid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.unlink, rid, await read_values(request))

    @app.get('/api/jobs/{jid}/research/overview')
    def overview(jid: str, request: Request):
        return research(request, jid).overview()

    @app.post('/api/jobs/{jid}/research/claims')
    async def create_claim(jid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.claim, await read_values(request))

    @app.post('/api/jobs/{jid}/research/claims/{cid}')
    async def edit_claim(jid: str, cid: str, request: Request):
        store = await run_in_threadpool(research, request, jid, True)
        return await run_in_threadpool(store.claim, await read_values(request), cid)
