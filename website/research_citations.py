from __future__ import annotations

from fastapi import HTTPException
from scripts.parse_footnotes import parse_docx

from .research_evidence import evidence_status
from .research_store import digest, packed, text


ROLES = {'support', 'qualification', 'counter', 'background'}
MAX_LINKS = 100
MAX_EVIDENCE_PER_LINK = 200
MAX_EVIDENCE_REFERENCES = 1000
_DERIVED_LOCATION = {'coverage', 'current', 'needs_recheck', 'recheck_reasons'}


def _object(value, name):
    if not isinstance(value, dict):
        raise ValueError(f'{name}须为对象。')
    return value


def _version(value, name, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f'{name}须为不小于 {minimum} 的整数，请刷新后提交所见版本。')
    return value


def _match_version(value, record, name):
    _version(value, name)
    if value != record['version']:
        raise HTTPException(409, f'{name}已变化，请刷新目标内容后重新判断。')


def _unique(items):
    return list(dict.fromkeys(items))


def _active(record):
    return not record.get('removed', False)


class ManuscriptResearch:
    def __init__(self, research):
        self.r = research

    def _manuscript(self, strict):
        job = self.r.store._job(self.r.jid)
        papers = [f for f in job.get('files', []) if f.get('kind') == 'docx']
        if not papers:
            return None, [], [], True
        paper = papers[0]
        name = str(paper.get('name', 'Word.docx')).replace('\\', '/').rsplit('/', 1)[-1]
        sha = paper.get('sha256')
        manuscript = {'name': name, 'sha256': sha, 'verified': False}
        problem = None
        if len(papers) != 1:
            problem = '任务包含多份 Word，无法确定当前稿件；请核对任务。'
        elif not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            problem = 'Word 上传哈希缺失或无效，请重新上传到新任务。'
        elif not isinstance(paper.get('path'), str) or not paper['path']:
            problem = 'Word 文件位置缺失，请重新上传到新任务。'
        else:
            try:
                parsed = parse_docx(paper['path'])
            except OSError:
                problem = 'Word 文件缺失或无法读取，请检查原文件并重试。'
            except ValueError:
                problem = 'Word 无法解析或读取期间发生变化，请核对原文件并重试。'
            else:
                if parsed['document_sha256'] != sha:
                    problem = 'Word 文件哈希已变化，请新建任务上传新稿后重新核查。'
        if problem:
            if strict:
                raise ValueError(problem)
            return manuscript, [], [problem + ' 已保留旧引用处，全部待重查。'], False
        manuscript['verified'] = True
        locations = []
        for citation in parsed['citations']:
            locations.append({
                **citation,
                'id': digest([self.r.jid, sha, citation['id']])[:32],
                'citation_id': citation['id'], 'label': citation['id'],
                'origin': 'automatic', 'manuscript_sha256': sha,
                'manuscript_name': name, 'scope_confirmed': False,
                'total': None, 'version': 0,
            })
        return manuscript, locations, list(parsed['warnings']), True

    def _locations(self, db, strict=True):
        manuscript, automatic, warnings, readable = self._manuscript(strict)
        current_hash = manuscript['sha256'] if manuscript else None
        automatic_ids = {loc['id'] for loc in automatic}
        locations = {loc['id']: loc for loc in automatic}
        # Stored anchors survive missing files and changed manuscripts unchanged.
        locations.update((loc['id'], loc) for loc in self.r.rows(db, 'locations'))
        for loc in locations.values():
            reasons = []
            if not readable or current_hash is None or loc['manuscript_sha256'] != current_hash:
                reasons.append('Word 文件缺失、不可读或版本变化，引用处待重查')
            elif loc['origin'] == 'automatic' and loc['id'] not in automatic_ids:
                reasons.append('当前 Word 中无法确认原引用锚点，引用处待重查')
            loc.update(current=not reasons, needs_recheck=bool(reasons), recheck_reasons=reasons)
        if any(loc['needs_recheck'] for loc in locations.values()):
            warnings.append('保留的历史引用处含待重查记录；旧稿核查不代表当前稿件已核完。')
        return manuscript, locations, _unique(warnings)

    def _uses(self, db, locations):
        works = {row['id']: row for row in self.r.rows(db, 'works')}
        claims = {row['id']: row for row in self.r.rows(db, 'claims')}
        evidence = {row['id']: row for row in self.r.rows(db, 'evidence')}
        evidence_reasons, source_cache = {}, {}
        result = self.r.rows(db, 'uses')
        for use in result:
            reasons = []
            loc = locations.get(use['location_id'])
            if loc is None or loc['needs_recheck'] or use.get('manuscript_sha256') != loc['manuscript_sha256']:
                reasons.append('Word 引用处缺失或版本变化')
            work = works.get(use['work_id'])
            if work is None or not _active(work):
                reasons.append('来源题录缺失或已解除')
            elif use.get('work_version') != work['version']:
                reasons.append('来源题录版本变化')
            for link in use.get('claim_links', []):
                claim = claims.get(link['claim_id'])
                if claim is None or not _active(claim):
                    reasons.append('关联论点缺失或已解除')
                elif link.get('claim_version') != claim['version']:
                    reasons.append('关联论点版本变化')
                for eid in link['evidence_ids']:
                    item = evidence.get(eid)
                    if item is None or not _active(item):
                        reasons.append('关联摘录缺失或已解除')
                        continue
                    if item['work_id'] != use['work_id']:
                        reasons.append('摘录所属来源变化')
                    if link.get('evidence_versions', {}).get(eid) != item['version']:
                        reasons.append('关联摘录版本变化')
                    if work is not None and not self._evidence_belongs(work, item):
                        reasons.append('题录与摘录文件的关联变化')
                    if eid not in evidence_reasons:
                        evidence_reasons[eid] = evidence_status(self.r.store, self.r.jid, item, source_cache)
                    reasons.extend(evidence_reasons[eid])
            use['recheck_reasons'] = _unique(reasons)
            use['needs_recheck'] = bool(reasons)
        return result

    @staticmethod
    def _evidence_belongs(work, evidence):
        return evidence['work_id'] == work['id'] and any(
            f['source_id'] == evidence['source_id'] and f['file_sha256'] == evidence['file_sha256']
            for f in work.get('files', [])
        )

    def _assemble(self, db, manuscript, locations, warnings):
        uses = self._uses(db, locations)
        grouped = {}
        for use in uses:
            if _active(use):
                grouped.setdefault(use['location_id'], []).append(use)
        works = self.r.rows(db, 'works')
        legacy = {item['id']: item for item in self.r.store._job(self.r.jid).get('citations', [])}
        for loc in locations.values():
            note = ''.join(loc.get('note_text', '').casefold().split())
            candidates = legacy.get(loc['citation_id'], {}).get('candidates', [])
            source_ids = {item['source_id'] for item in candidates}
            suggestions = []
            for work in works:
                title = ''.join(work['title'].casefold().split())
                reason = None
                if work['doi'] and work['doi'] in note:
                    reason = '脚注文字含该 DOI；仅为候选，须确认实际用途'
                elif len(title) >= 4 and title in note:
                    reason = '脚注文字含该题名；仅为候选，须核对作者与版本'
                elif any(file['source_id'] in source_ids for file in work['files']):
                    reason = '原核验引擎提出此 PDF 候选；尚未自动登记研究关系'
                if reason:
                    suggestions.append({'work_id': work['id'], 'title': work['title'], 'reason': reason})
            loc['suggestions'] = suggestions
            entries = grouped.get(loc['id'], [])
            confirmed = loc.get('scope_confirmed') is True and type(loc.get('total')) is int and loc['total'] > 0
            loc['coverage'] = {
                'registered': len({u['work_id'] for u in entries}),
                'checked': len({u['work_id'] for u in entries if u.get('checked') is True and not u['needs_recheck']}),
                'total': loc['total'] if confirmed else None,
                'scope_confirmed': confirmed,
            }
        return {
            'locations': list(locations.values()), 'uses': uses,
            'counts': {origin: sum(loc['origin'] == origin for loc in locations.values())
                       for origin in ('automatic', 'manual')},
            'manuscript': manuscript, 'warnings': warnings,
        }

    def records(self, db, strict=True):
        """Use the caller's SQL snapshot, including when producing a report."""
        with self.r.store.lock:
            return self._assemble(db, *self._locations(db, strict))

    def view(self):
        with self.r.reading() as db:
            return self.records(db, strict=False)

    @staticmethod
    def _current_location(locations, location_id):
        if location_id not in locations:
            raise KeyError('当前任务中不存在该引用处。')
        location = locations[location_id]
        if not location['current']:
            raise ValueError('该引用处属于旧稿或待重查，不能绑定当前核查；请核对 Word 后重试。')
        return location

    def _insert_location(self, db, location):
        content = {k: v for k, v in location.items() if k not in _DERIVED_LOCATION}
        record = {**self.r.fresh(content), 'id': location['id']}
        db.execute('INSERT INTO locations (id,jid,body) VALUES (?,?,?)',
                   (record['id'], self.r.jid, packed(record)))
        return record

    def manual(self, values):
        _object(values, '手动引用处')
        content = {
            'label': text(values.get('label'), '引用标记', 200, True),
            'sentence': text(values.get('sentence'), '引用句', 20000, True),
            'note_text': text(values.get('note_text', ''), '出处原文', 20000),
            'request_id': text(values.get('request_id'), '请求编号', 128, True),
        }
        with self.r.transaction() as db:
            manuscript, locations, warnings = self._locations(db)
            if manuscript is None:
                raise ValueError('请先上传当前 Word 稿件，再登记手动引用处。')
            sha = manuscript['sha256']
            lid = digest([self.r.jid, sha, 'manual', content['request_id']])[:32]
            previous = locations.get(lid)
            if previous:
                if any(previous.get(k) != v for k, v in content.items()):
                    raise HTTPException(409, '此请求编号已登记不同内容，请刷新或使用新的请求编号。')
            else:
                record = self._insert_location(db, {
                    **content, 'id': lid, 'origin': 'manual', 'kind': 'manual',
                    'citation_id': None, 'number': None, 'paragraph': None, 'anchor_offset': None,
                    'manuscript_sha256': sha, 'manuscript_name': manuscript['name'],
                    'scope_confirmed': False, 'total': None, 'warnings': [],
                })
                locations[lid] = {**record, 'current': True, 'needs_recheck': False, 'recheck_reasons': []}
            self._assemble(db, manuscript, locations, warnings)
            return {'location': locations[lid]}

    def scope(self, location_id, values):
        location_id = text(location_id, '引用处编号', 80, True)
        _object(values, '分项总数确认')
        version = _version(values.get('version'), '引用处版本', 0)
        if 'total' not in values:
            raise ValueError('请提供 total；撤回总数确认时请明确传 null。')
        total = values['total']
        if total is not None and (type(total) is not int or total <= 0):
            raise ValueError('分项总数须为正整数或 null。')
        with self.r.transaction() as db:
            manuscript, locations, warnings = self._locations(db)
            previous = self._current_location(locations, location_id)
            if version != previous['version']:
                raise HTTPException(409, '引用处已被保存或更新，请刷新后重新确认总数。')
            registered = {u['work_id'] for u in self.r.rows(db, 'uses')
                          if u['location_id'] == location_id and _active(u)}
            if total is not None and total < len(registered):
                raise ValueError('分项总数不能少于已登记的不同来源数量。')
            content = {'total': total, 'scope_confirmed': total is not None}
            if previous['version'] == 0:
                record = self._insert_location(db, {**previous, **content})
            else:
                stored = self.r.get(db, 'locations', location_id)
                record = self.r.revise(stored, content, version)
                self.r.save_body(db, 'locations', record)
            locations[location_id] = {**record, 'current': True, 'needs_recheck': False, 'recheck_reasons': []}
            self._assemble(db, manuscript, locations, warnings)
            return {'location': locations[location_id]}

    @staticmethod
    def _link_inputs(values):
        links = values.get('claim_links', [])
        if not isinstance(links, list) or len(links) > MAX_LINKS:
            raise ValueError(f'论点关联须为最多 {MAX_LINKS} 项的列表。')
        result, seen, references = [], set(), 0
        for link in links:
            _object(link, '论点关联')
            cid = text(link.get('claim_id'), '论点编号', 80, True)
            if cid in seen:
                raise ValueError('同一来源分项不能重复登记同一论点，请合并摘录。')
            seen.add(cid)
            role = link.get('role')
            if not isinstance(role, str) or role not in ROLES:
                raise ValueError('请选择支持、限定条件、反证或背景。')
            ids = link.get('evidence_ids')
            if not isinstance(ids, list) or len(ids) > MAX_EVIDENCE_PER_LINK:
                raise ValueError(f'摘录编号须为最多 {MAX_EVIDENCE_PER_LINK} 项的列表。')
            ids = [text(eid, '摘录编号', 80, True) for eid in ids]
            if len(ids) != len(set(ids)):
                raise ValueError('同一论点关联中不能重复登记摘录。')
            references += len(ids)
            if references > MAX_EVIDENCE_REFERENCES:
                raise ValueError(f'一个来源分项最多关联 {MAX_EVIDENCE_REFERENCES} 条摘录引用。')
            versions = _object(link.get('evidence_versions'), '摘录版本映射')
            if set(versions) != set(ids):
                raise ValueError('evidence_versions 须逐一提供全部所选摘录的版本；无摘录时传空对象。')
            for version in versions.values():
                _version(version, '摘录版本')
            result.append({
                'claim_id': cid, 'role': role, 'evidence_ids': sorted(ids),
                'reason': text(link.get('reason'), '关联理由', required=True),
                'claim_version': _version(link.get('claim_version'), '论点版本'),
                'evidence_versions': dict(versions),
            })
        return sorted(result, key=lambda link: link['claim_id'])

    def use(self, values, entity_id=None):
        _object(values, '来源分项')
        lid = text(values.get('location_id'), '引用处编号', 80, True)
        wid = text(values.get('work_id'), '来源题录编号', 80, True)
        if entity_id is not None:
            entity_id = text(entity_id, '分项编号', 80, True)
        checked = values.get('checked')
        if type(checked) is not bool:
            raise ValueError('checked 须明确为 true 或 false；登记不等于核完。')
        reason = text(values.get('reason', ''), '作者核查理由', required=checked)
        links = self._link_inputs(values)
        work_version = _version(values.get('work_version'), '题录版本')
        with self.r.transaction() as db:
            manuscript, locations, warnings = self._locations(db)
            location = self._current_location(locations, lid)
            work = self.r.get(db, 'works', wid)
            previous = self.r.get(db, 'uses', entity_id) if entity_id else None
            if previous and (previous['location_id'] != lid or previous['work_id'] != wid):
                raise ValueError('修改分项不能更换引用处或来源，请登记新的分项。')
            claims, evidence = {}, {}
            for link in links:
                cid = link['claim_id']
                claims[cid] = self.r.get(db, 'claims', cid)
                for eid in link['evidence_ids']:
                    if eid not in evidence:
                        evidence[eid] = self.r.get(db, 'evidence', eid)
            _match_version(work_version, work, '题录版本')
            if not _active(work):
                raise ValueError('来源题录已解除，请刷新后选择有效题录。')
            for link in links:
                claim = claims[link['claim_id']]
                _match_version(link['claim_version'], claim, '论点版本')
                if not _active(claim):
                    raise ValueError('所选论点已解除，请重新选择。')
                link['claim_snapshot'] = {k: claim[k] for k in ('id', 'version', 'text')}
                snapshots = []
                for eid in link['evidence_ids']:
                    item = evidence[eid]
                    if not _active(item) or not self._evidence_belongs(work, item):
                        raise ValueError('每个分项只能关联该题录及其已绑定文件的有效摘录。')
                    _match_version(link['evidence_versions'][eid], item, '摘录版本')
                    snapshots.append({k: item[k] for k in (
                        'id', 'version', 'work_id', 'source_id', 'file_sha256', 'source_title',
                        'excerpt', 'segments', 'text_origin', 'page_mapping', 'note',
                        'paraphrase', 'translation', 'model_summary',
                    ) if k in item})
                link['evidence_snapshots'] = snapshots
            content = {
                'location_id': lid, 'work_id': wid, 'checked': checked, 'reason': reason,
                'claim_links': links, 'work_version': work_version,
                'work_snapshot': {k: work[k] for k in ('id', 'version', 'title', 'doi', 'authors', 'year', 'files') if k in work},
                'manuscript_sha256': location['manuscript_sha256'], 'removed': False,
            }
            existing = next((u for u in self.r.rows(db, 'uses') if u['location_id'] == lid and u['work_id'] == wid), None)
            if previous is None or not _active(previous):
                registered = {u['work_id'] for u in self.r.rows(db, 'uses') if u['location_id'] == lid and _active(u)}
                if location['scope_confirmed'] and len(registered | {wid}) > location['total']:
                    raise ValueError('登记来源将超过已确认分项总数，请先修改总数或撤回确认。')
            if previous:
                record = self.r.revise(previous, content, values.get('version'))
                self.r.save_body(db, 'uses', record)
            elif existing and _active(existing):
                if any(existing.get(k) != v for k, v in content.items()):
                    raise HTTPException(409, '此引用处的来源分项已存在，请带当前分项版本修改。')
                record = existing
            elif existing:
                # A withdrawn 分项 keeps its row and history; re-registering revives it.
                if values.get('version') is not None and values['version'] != existing['version']:
                    raise HTTPException(409, '内容已被其他窗口更新，请刷新后重新登记。')
                record = self.r.revise(existing, content, existing['version'])
                self.r.save_body(db, 'uses', record)
            else:
                if location['version'] == 0:
                    saved = self._insert_location(db, location)
                    locations[lid] = {**saved, 'current': True, 'needs_recheck': False, 'recheck_reasons': []}
                record = self.r.fresh(content)
                db.execute('INSERT INTO uses (id,jid,location_id,work_id,body) VALUES (?,?,?,?,?)',
                           (record['id'], self.r.jid, lid, wid, packed(record)))
            # Derived flags are response-only, never written into judgment history.
            return {'use': next(u for u in self._uses(db, locations) if u['id'] == record['id'])}

    def remove_use(self, uid, values):
        uid = text(uid, '分项编号', 80, True)
        with self.r.transaction() as db:
            previous = self.r.get(db, 'uses', uid)
            if not _active(previous):
                raise HTTPException(409, '该来源分项已撤回，无需重复操作。')
            record = self.r.revise(previous, {'removed': True}, values.get('version'))
            self.r.save_body(db, 'uses', record)
            return {'use': record}

    def reverse(self, work_id):
        work_id = text(work_id, '来源题录编号', 80, True)
        with self.r.reading() as db:
            work = next((w for w in self.r.rows(db, 'works') if w['id'] == work_id), None)
            if work is None:
                raise KeyError('当前任务中不存在该来源题录。')
            data = self.records(db, strict=False)
            locations = {loc['id']: loc for loc in data['locations']}
            active = [u for u in data['uses'] if _active(u)]
            uses = [dict(u, location=locations.get(u['location_id'])) for u in active if u['work_id'] == work_id]
            used_here = {u['location_id'] for u in uses}
            used_anywhere = {u['location_id'] for u in active}
            linked_claims = {link['claim_id'] for u in uses for link in u['claim_links']}
            eids = {e['id'] for e in self.r.rows(db, 'evidence') if e['work_id'] == work_id and _active(e)}
            cids = {c['id'] for c in self.r.rows(db, 'claims') if _active(c)}
            outline = {rel['claim_id'] for rel in self.r.rows(db, 'relations')
                       if _active(rel) and rel['evidence_id'] in eids and rel['claim_id'] in cids}
            source_ids = {f['source_id'] for f in work.get('files', [])}
            candidate_citations = set()
            for citation in self.r.store._job(self.r.jid).get('citations', []):
                candidates = {c.get('source_id') for c in citation.get('candidates', [])}
                candidates.add(citation.get('source_id'))
                if candidates & source_ids:
                    candidate_citations.add(citation['id'])
            current = [loc for loc in locations.values() if loc['current']]
            return {
                'uses': uses,
                'candidate_count': sum(loc['citation_id'] in candidate_citations and loc['id'] not in used_here for loc in current),
                'unlinked_count': sum(loc['id'] not in used_anywhere for loc in current),
                'outline_only_count': len(outline - linked_claims),
            }
