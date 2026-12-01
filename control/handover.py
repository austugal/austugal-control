"""Shift handover: owned operational items that carry across shifts until someone resolves them.

Handover records are operational communication, not hotel state. They stay writable while hotel
writes are paused, because a paused property still has to hand its open issues to the next shift.
"""
import hashlib
import json
import secrets
from .store import Fault, canonical, fields, require, string

CATEGORIES = ('reconciliation', 'reservations', 'payments', 'guest', 'maintenance', 'supplier', 'stock', 'other')
PRIORITIES = ('low', 'normal', 'high', 'urgent')
OPERATIONAL = ['manager', 'staff']
TRANSITIONS = {('open', 'in_progress'), ('open', 'resolved'), ('in_progress', 'resolved'), ('resolved', 'open')}
IMPORT_KINDS = ('Different', 'Only in ', 'Duplicate key in ')
MAX_IMPORT_ROWS = 50


def text(value, maximum, code='invalid_value'):
    """Optional free text: a string up to `maximum` characters, possibly empty."""
    require(isinstance(value, str) and len(value) <= maximum, code, f'Text must be {maximum} characters or fewer.')
    return value.strip()


def due_time(value):
    if value is None:
        return None
    require(type(value) in (int, float) and 0 < value < 4102444800, 'invalid_due', 'Due time must be a Unix timestamp or null.')
    return float(value)


def owner_account(db, actor, owner):
    string(owner, 80)
    row = db.execute('SELECT id,role,active,property_id FROM users WHERE id=?', (owner,)).fetchone()
    require(row is not None and row['active'] and row['property_id'] == actor['property_id'] and row['role'] in OPERATIONAL,
            'invalid_owner', 'The owner must be an active front desk or manager account at this property.', 409)
    return row['id']


def record(store, db, actor, item_id, action, detail=None):
    db.execute('INSERT INTO handover_history(property_id,item_id,actor,action,detail,created) VALUES(?,?,?,?,?,?)',
               (actor['property_id'], item_id, actor['id'], action, canonical(detail or {}), store.clock()))


def insert_item(store, db, actor, item, source, source_ref, fingerprint):
    hid = 'H-' + secrets.token_hex(6)
    db.execute('INSERT INTO handover_items(id,property_id,title,detail,category,priority,location,owner,due,status,source,source_ref,fingerprint,created,created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (hid, actor['property_id'], item['title'], item['detail'], item['category'], item['priority'], item['location'],
                item['owner'], item['due'], 'open', source, source_ref, fingerprint, store.clock(), actor['id']))
    record(store, db, actor, hid, 'created', {'owner': item['owner'], 'priority': item['priority'], 'source': source})
    return hid


def create_item(store, actor, data):
    fields(data, ['title', 'category', 'priority', 'owner', 'idempotency_key'], ['detail', 'location', 'due'])
    key = string(data['idempotency_key'], 100)
    item = {'title': string(data['title'], 120), 'detail': text(data.get('detail', ''), 1000),
            'location': text(data.get('location', ''), 80), 'due': due_time(data.get('due'))}
    require(data['category'] in CATEGORIES, 'invalid_category', 'Choose a listed category.')
    require(data['priority'] in PRIORITIES, 'invalid_priority', 'Choose low, normal, high or urgent.')
    item['category'], item['priority'] = data['category'], data['priority']
    fingerprint = hashlib.sha256(canonical({k: data.get(k) for k in ('title', 'detail', 'category', 'priority', 'location', 'owner', 'due')}).encode()).hexdigest()
    with store.tx() as db:
        actor = store.principal(db, actor, OPERATIONAL)
        source_ref = f"manual:{actor['id']}:{key}"
        old = db.execute('SELECT id,fingerprint FROM handover_items WHERE property_id=? AND source_ref=?', (actor['property_id'], source_ref)).fetchone()
        if old:
            require(old['fingerprint'] == fingerprint, 'idempotency_conflict', 'This request key was already used for different input.', 409)
            return {'id': old['id'], 'replayed': True}
        item['owner'] = owner_account(db, actor, data['owner'])
        hid = insert_item(store, db, actor, item, 'manual', source_ref, fingerprint)
        store.audit(db, actor, 'handover.item.created', hid, {'category': item['category'], 'priority': item['priority']})
        return {'id': hid, 'replayed': False}


def update_item(store, actor, hid, data):
    fields(data, ['version'], ['status', 'owner', 'priority', 'due', 'resolution', 'note'])
    require(type(data['version']) is int, 'invalid_item', 'Supply the item version from current state.')
    require(len(data) > 1, 'no_change', 'Nothing to change.')
    if 'priority' in data:
        require(data['priority'] in PRIORITIES, 'invalid_priority', 'Choose low, normal, high or urgent.')
    if 'status' in data:
        require(data['status'] in ('open', 'in_progress', 'resolved'), 'invalid_status', 'Choose open, in progress or resolved.')
    note = string(data['note'], 500) if 'note' in data else None
    resolution = string(data['resolution'], 500) if 'resolution' in data else None
    due = due_time(data['due']) if 'due' in data else None
    with store.tx() as db:
        actor = store.principal(db, actor, OPERATIONAL)
        row = db.execute('SELECT * FROM handover_items WHERE id=? AND property_id=?', (hid, actor['property_id'])).fetchone()
        require(row is not None, 'not_found', 'Handover item not found.', 404)
        require(row['version'] == data['version'], 'stale_item', 'This item changed. Refresh it before updating.', 409)
        changes, sets, params = [], [], []
        status = data.get('status', row['status'])
        if status != row['status']:
            require((row['status'], status) in TRANSITIONS, 'invalid_transition', 'That status change is not allowed.', 409)
            if status == 'resolved':
                require(resolution is not None, 'resolution_required', 'Say how the item was resolved.', 409)
                sets += ['resolution=?', 'resolved_by=?', 'resolved_at=?']; params += [resolution, actor['id'], store.clock()]
            if row['status'] == 'resolved':
                require(actor['role'] == 'manager', 'forbidden', 'Only a manager can reopen a resolved item.', 403)
                require(note is not None, 'note_required', 'Say why the item is reopened.', 409)
                sets += ['resolution=NULL', 'resolved_by=NULL', 'resolved_at=NULL']
            sets.append('status=?'); params.append(status)
            changes.append(('status', {'from': row['status'], 'to': status} | ({'resolution': resolution} if status == 'resolved' else {})))
        else:
            require(resolution is None, 'invalid_transition', 'A resolution applies only when resolving an item.', 409)
            require(row['status'] != 'resolved' or set(data) <= {'version', 'note', 'status'}, 'invalid_transition', 'Reopen a resolved item before changing it.', 409)
        if 'owner' in data and data['owner'] != row['owner']:
            owner = owner_account(db, actor, data['owner'])
            sets.append('owner=?'); params.append(owner); changes.append(('reassigned', {'from': row['owner'], 'to': owner}))
        if 'priority' in data and data['priority'] != row['priority']:
            sets.append('priority=?'); params.append(data['priority']); changes.append(('priority', {'from': row['priority'], 'to': data['priority']}))
        if 'due' in data and due != row['due']:
            sets.append('due=?'); params.append(due); changes.append(('due', {'from': row['due'], 'to': due}))
        if note is not None:
            changes.append(('note', {'text': note}))
        require(changes, 'no_change', 'Nothing to change.', 409)
        db.execute(f"UPDATE handover_items SET {','.join(sets + ['version=version+1'])} WHERE id=?", params + [hid])
        for action, detail in changes:
            record(store, db, actor, hid, action, detail)
        store.audit(db, actor, 'handover.item.updated', hid, {'changes': [action for action, _ in changes]})
        return {'id': hid, 'status': status, 'version': row['version'] + 1}


def import_exceptions(store, actor, data):
    """Create one item per reconciliation exception. Re-importing the same exception creates nothing."""
    fields(data, ['source', 'label_a', 'label_b', 'rows'], ['owner'])
    require(data['source'] == 'crosscheck', 'unsupported_source', 'Only Crosscheck exception files are supported.')
    label_a, label_b = string(data['label_a'], 60), string(data['label_b'], 60)
    rows = data['rows']
    require(isinstance(rows, list) and 0 < len(rows) <= MAX_IMPORT_ROWS, 'invalid_rows', f'Send between 1 and {MAX_IMPORT_ROWS} rows per request.')
    prepared = []
    for row in rows:
        fields(row, ['exception', 'key', 'field', 'value_a', 'value_b', 'difference'])
        exception, key = string(row['exception'], 120), string(row['key'], 120)
        require(exception == 'Different' or exception.startswith(IMPORT_KINDS[1:]), 'invalid_rows', 'Unrecognised exception type.')
        clean = {'exception': exception, 'key': key} | {name: text(row[name], 200) for name in ('field', 'value_a', 'value_b', 'difference')}
        if exception == 'Different':
            detail = f"{clean['field']}. {label_a}: {clean['value_a'] or '(blank)'}. {label_b}: {clean['value_b'] or '(blank)'}."
            if clean['difference']:
                detail += f" Difference: {clean['difference']}."
        elif exception.startswith('Only in '):
            detail = f'The record exists in one system only. Compared {label_a} with {label_b}.'
        else:
            detail = f"The key appears more than once ({clean['field'] or 'row not stated'}). Compared {label_a} with {label_b}."
        ref = 'crosscheck:' + hashlib.sha256(canonical({'a': label_a, 'b': label_b, 'row': clean}).encode()).hexdigest()[:40]
        prepared.append((ref, {'title': f'{exception}: {key}'[:120], 'detail': detail, 'category': 'reconciliation',
                               'priority': 'high' if exception.startswith('Only in ') else 'normal', 'location': '', 'due': None}))
    with store.tx() as db:
        actor = store.principal(db, actor, OPERATIONAL)
        owner = owner_account(db, actor, data.get('owner', actor['id']))
        created, skipped = [], 0
        for ref, item in prepared:
            if db.execute('SELECT 1 FROM handover_items WHERE property_id=? AND source_ref=?', (actor['property_id'], ref)).fetchone():
                skipped += 1; continue
            created.append(insert_item(store, db, actor, item | {'owner': owner}, 'crosscheck', ref, ref))
        store.audit(db, actor, 'handover.imported', detail={'source': 'crosscheck', 'created': len(created), 'skipped': skipped})
        return {'created': created, 'skipped': skipped}


def submit(store, actor, data):
    """Hand the property's unresolved items to the next shift. Earlier unacknowledged handovers are superseded."""
    fields(data, ['note', 'idempotency_key'])
    note, key = text(data['note'], 1000), string(data['idempotency_key'], 100)
    fingerprint = hashlib.sha256(note.encode()).hexdigest()
    with store.tx() as db:
        actor = store.principal(db, actor, OPERATIONAL)
        old = db.execute('SELECT id,fingerprint FROM handovers WHERE property_id=? AND from_user=? AND idem=?', (actor['property_id'], actor['id'], key)).fetchone()
        if old:
            require(old['fingerprint'] == fingerprint, 'idempotency_conflict', 'This request key was already used for different input.', 409)
            return {'id': old['id'], 'replayed': True}
        items = [dict(r) for r in db.execute("SELECT id,status,priority,owner,version FROM handover_items WHERE property_id=? AND status!='resolved' ORDER BY created,id", (actor['property_id'],))]
        db.execute("UPDATE handovers SET status='superseded' WHERE property_id=? AND status='pending'", (actor['property_id'],))
        sid = 'S-' + secrets.token_hex(6)
        db.execute('INSERT INTO handovers(id,property_id,from_user,note,items,status,created,idem,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)',
                   (sid, actor['property_id'], actor['id'], note, canonical(items), 'pending', store.clock(), key, fingerprint))
        store.audit(db, actor, 'handover.submitted', sid, {'open_items': len(items)})
        return {'id': sid, 'open_items': len(items), 'replayed': False}


def acknowledge(store, actor, sid):
    with store.tx() as db:
        actor = store.principal(db, actor, OPERATIONAL)
        row = db.execute('SELECT * FROM handovers WHERE id=? AND property_id=?', (sid, actor['property_id'])).fetchone()
        require(row is not None, 'not_found', 'Handover not found.', 404)
        require(row['from_user'] != actor['id'], 'self_acknowledgement', 'The incoming person must acknowledge a handover, not its author.', 403)
        if row['status'] == 'acknowledged' and row['acknowledged_by'] == actor['id']:
            return {'id': sid, 'status': 'acknowledged', 'replayed': True}
        require(row['status'] == 'pending', 'invalid_state', 'This handover was already acknowledged or replaced by a newer one.', 409)
        db.execute("UPDATE handovers SET status='acknowledged',acknowledged_by=?,acknowledged_at=? WHERE id=?", (actor['id'], store.clock(), sid))
        store.audit(db, actor, 'handover.acknowledged', sid, {'open_items': len(json.loads(row['items']))})
        return {'id': sid, 'status': 'acknowledged', 'replayed': False}


def view(store, db, actor):
    """Property-scoped handover state for operational roles. Agent identities receive nothing."""
    empty = {'items': [], 'history': [], 'shifts': [], 'people': [], 'categories': list(CATEGORIES), 'priorities': list(PRIORITIES), 'now': store.clock()}
    if actor['role'] not in OPERATIONAL:
        return empty
    prop = actor['property_id']
    items = [dict(r) for r in db.execute('SELECT id,title,detail,category,priority,location,owner,due,status,version,source,created,created_by,resolution,resolved_by,resolved_at FROM handover_items WHERE property_id=? ORDER BY created DESC,id LIMIT 500', (prop,))]
    history = [dict(r) | {'detail': json.loads(r['detail'])} for r in db.execute('SELECT seq,item_id,actor,action,detail,created FROM handover_history WHERE property_id=? ORDER BY seq DESC LIMIT 400', (prop,))]
    shifts = []
    for r in db.execute('SELECT id,from_user,note,items,status,created,acknowledged_by,acknowledged_at FROM handovers WHERE property_id=? ORDER BY created DESC,rowid DESC LIMIT 20', (prop,)):
        shift = dict(r); shift['items'] = json.loads(shift['items']); shifts.append(shift)
    people = [dict(r) for r in db.execute("SELECT id,role FROM users WHERE property_id=? AND active=1 AND role IN ('manager','staff') ORDER BY id", (prop,))]
    return empty | {'items': items, 'history': history, 'shifts': shifts, 'people': people}
