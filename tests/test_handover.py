import concurrent.futures
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from control import handover
from control.server import Server
from control.store import Store
import test_control


class Base(test_control.Base):
    def item(self,actor=None,key='item',**changes):
        data={'title':'OTA booking missing in PMS','category':'reservations','priority':'high','owner':'lis-desk','idempotency_key':key}|changes
        return handover.create_item(self.s,actor or self.staff,data)['id']
    def view(self,actor=None): return self.s.state(actor or self.staff)['handover']
    def get(self,hid,actor=None): return next(i for i in self.view(actor)['items'] if i['id']==hid)
    def log(self,hid): return [h['action'] for h in reversed(self.view()['history']) if h['item_id']==hid]
    def update(self,hid,actor=None,**changes):
        return handover.update_item(self.s,actor or self.staff,hid,{'version':self.get(hid)['version']}|changes)
    def rows(self,count=3):
        base=[{'exception':'Different','key':'48210033','field':'Total Amount / Gross','value_a':'1480.00','value_b':'1.520,00','difference':'40'},
              {'exception':'Only in Channel manager','key':'48210040','field':'','value_a':'','value_b':'','difference':''},
              {'exception':'Duplicate key in PMS','key':'48210031','field':'row 7','value_a':'','value_b':'','difference':''}]
        return base[:count]
    def imported(self,rows=None,actor=None,**extra):
        return handover.import_exceptions(self.s,actor or self.staff,{'source':'crosscheck','label_a':'PMS','label_b':'Channel manager','rows':rows or self.rows()}|extra)


class Items(Base):
    def test_item_persists_with_owner_history_and_restart(self):
        hid=self.item(detail='Guest arrives tonight',location='Front desk',due=self.now+3600)
        self.s=Store(self.tmp.name,clock=lambda:self.now)
        item=self.get(hid)
        self.assertEqual((item['status'],item['owner'],item['priority'],item['version'],item['source']),('open','lis-desk','high',1,'manual'))
        self.assertEqual(item['due'],self.now+3600); self.assertEqual(self.log(hid),['created'])
    def test_create_is_idempotent_and_rejects_changed_input(self):
        first=self.item(); self.assertEqual(self.item(),first)
        self.assertTrue(handover.create_item(self.s,self.staff,{'title':'OTA booking missing in PMS','category':'reservations','priority':'high','owner':'lis-desk','idempotency_key':'item'})['replayed'])
        self.fault('idempotency_conflict',self.item,title='Different title')
        self.assertEqual(len(self.view()['items']),1)
    def test_same_key_from_two_accounts_creates_two_items(self):
        self.assertNotEqual(self.item(),self.item(actor=self.manager))
    def test_concurrent_identical_creates_yield_one_item(self):
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            ids={f.result() for f in [pool.submit(self.item) for _ in range(8)]}
        self.assertEqual(len(ids),1); self.assertEqual(len(self.view()['items']),1)
    def test_validation_is_strict(self):
        self.fault('invalid_category',self.item,category='gossip')
        self.fault('invalid_priority',self.item,priority='critical')
        self.fault('invalid_value',self.item,title='   ')
        self.fault('invalid_value',self.item,title='x'*121)
        self.fault('invalid_value',self.item,detail='x'*1001)
        for bad in ('tomorrow',True,-5,0,5e12): self.fault('invalid_due',self.item,due=bad)
        self.fault('invalid_fields',self.item,property_id='MEL')
        self.fault('invalid_fields',handover.create_item,self.s,self.staff,{'title':'No key'})
        self.assertEqual(self.view()['items'],[])
    def test_owner_must_be_active_operational_account_at_this_property(self):
        for owner in ('lis-concierge','mel-manager','nobody'): self.fault('invalid_owner',self.item,owner=owner)
        with self.s.tx() as db: db.execute("UPDATE users SET active=0 WHERE id='lis-manager'")
        self.fault('invalid_owner',self.item,owner='lis-manager')
    def test_lifecycle_requires_a_resolution_and_bumps_version(self):
        hid=self.item()
        self.assertEqual(self.update(hid,status='in_progress')['version'],2)
        self.fault('resolution_required',self.update,hid,status='resolved')
        self.fault('invalid_value',self.update,hid,status='resolved',resolution='  ')
        self.update(hid,status='resolved',resolution='Booking re-sent from the channel manager and confirmed in the PMS')
        item=self.get(hid)
        self.assertEqual((item['status'],item['resolved_by'],item['resolved_at'],item['version']),('resolved','lis-desk',self.now,3))
        self.assertEqual(self.log(hid),['created','status','status'])
    def test_stale_version_and_invalid_transitions_change_nothing(self):
        hid=self.item()
        self.fault('stale_item',handover.update_item,self.s,self.staff,hid,{'version':7,'status':'in_progress'})
        self.fault('invalid_item',handover.update_item,self.s,self.staff,hid,{'version':'1','status':'in_progress'})
        self.fault('invalid_status',self.update,hid,status='closed')
        self.fault('invalid_transition',self.update,hid,resolution='Resolution without resolving')
        self.update(hid,status='resolved',resolution='Done')
        self.fault('invalid_transition',self.update,hid,actor=self.manager,status='in_progress')
        self.fault('invalid_transition',self.update,hid,priority='low')
        self.assertEqual(self.get(hid)['version'],2)
    def test_only_a_manager_reopens_and_must_say_why(self):
        hid=self.item(); self.update(hid,status='resolved',resolution='Done')
        self.fault('forbidden',self.update,hid,status='open',note='Guest called again')
        self.fault('note_required',self.update,hid,actor=self.manager,status='open')
        self.update(hid,actor=self.manager,status='open',note='Guest called again')
        item=self.get(hid); self.assertEqual((item['status'],item['resolution'],item['resolved_by'],item['resolved_at']),('open',None,None,None))
    def test_reassign_priority_due_and_note_are_recorded(self):
        hid=self.item()
        self.update(hid,owner='lis-manager',priority='urgent',due=self.now+600,note='Escalated to the duty manager')
        item=self.get(hid); self.assertEqual((item['owner'],item['priority'],item['due']),('lis-manager','urgent',self.now+600))
        self.assertEqual(self.log(hid),['created','reassigned','priority','due','note'])
        entry=next(h for h in self.view()['history'] if h['action']=='reassigned')
        self.assertEqual(entry['detail'],{'from':'lis-desk','to':'lis-manager'}); self.assertEqual(entry['actor'],'lis-desk')
        self.fault('invalid_owner',self.update,hid,owner='lis-upsell')
    def test_unchanged_values_are_not_a_change(self):
        hid=self.item()
        self.fault('no_change',handover.update_item,self.s,self.staff,hid,{'version':1})
        self.fault('no_change',self.update,hid,owner='lis-desk',priority='high',status='open')
        self.assertEqual(self.get(hid)['version'],1); self.assertEqual(self.log(hid),['created'])
    def test_resolved_item_accepts_a_note_only(self):
        hid=self.item(); self.update(hid,status='resolved',resolution='Done')
        self.update(hid,note='Confirmed with the guest at checkout'); self.assertEqual(self.log(hid)[-1],'note')
        self.update(hid,status='resolved',note='Second confirmation'); self.assertEqual(self.get(hid)['status'],'resolved')
        self.fault('invalid_transition',self.update,hid,owner='lis-manager',note='Try to reassign')


class Shifts(Base):
    def submit(self,actor=None,note='Two arrivals still to check',key='shift'):
        return handover.submit(self.s,actor or self.staff,{'note':note,'idempotency_key':key})
    def test_unresolved_items_carry_forward_until_resolved(self):
        first,second,done=self.item(key='a'),self.item(key='b'),self.item(key='c')
        self.update(second,status='in_progress'); self.update(done,status='resolved',resolution='Done')
        one=self.submit(); self.assertEqual(one['open_items'],2)
        shift=self.view()['shifts'][0]
        self.assertEqual({i['id'] for i in shift['items']},{first,second}); self.assertEqual(shift['status'],'pending')
        handover.acknowledge(self.s,self.manager,one['id'])
        self.update(first,actor=self.manager,status='resolved',resolution='Fixed overnight')
        two=self.submit(actor=self.manager,key='next'); self.assertEqual(two['open_items'],1)
        self.assertEqual([i['id'] for i in self.view()['shifts'][0]['items']],[second])
    def test_author_cannot_acknowledge_own_handover(self):
        sid=self.submit()['id']
        self.fault('self_acknowledgement',handover.acknowledge,self.s,self.staff,sid)
        self.assertEqual(self.view()['shifts'][0]['status'],'pending')
    def test_acknowledgement_is_recorded_once(self):
        sid=self.submit()['id']
        self.assertFalse(handover.acknowledge(self.s,self.manager,sid)['replayed'])
        self.assertTrue(handover.acknowledge(self.s,self.manager,sid)['replayed'])
        shift=self.view()['shifts'][0]
        self.assertEqual((shift['status'],shift['acknowledged_by'],shift['acknowledged_at']),('acknowledged','lis-manager',self.now))
    def test_newer_handover_supersedes_an_unacknowledged_one(self):
        old=self.submit()['id']; new=self.submit(actor=self.manager,key='newer')['id']
        self.fault('invalid_state',handover.acknowledge,self.s,self.manager,old)
        self.assertEqual({s['id']:s['status'] for s in self.view()['shifts']},{old:'superseded',new:'pending'})
        handover.acknowledge(self.s,self.staff,new)
    def test_submit_is_idempotent(self):
        first=self.submit(); again=self.submit()
        self.assertEqual(first['id'],again['id']); self.assertTrue(again['replayed'])
        self.fault('idempotency_conflict',self.submit,note='A different note')
        self.assertEqual(len(self.view()['shifts']),1)
    def test_empty_handover_and_note_limits(self):
        self.assertEqual(self.submit(note='')['open_items'],0)
        self.fault('invalid_value',self.submit,note='x'*1001,key='long')
        self.fault('invalid_value',self.submit,note=None,key='none')
    def test_handover_continues_while_hotel_writes_are_paused(self):
        self.policy(paused=True)
        self.fault('paused',self.proposal)
        hid=self.item(); self.update(hid,status='in_progress')
        handover.acknowledge(self.s,self.manager,self.submit()['id'])


class Imports(Base):
    def test_import_creates_one_owned_item_per_exception(self):
        result=self.imported(); self.assertEqual((len(result['created']),result['skipped']),(3,0))
        items={i['title']:i for i in self.view()['items']}
        self.assertEqual(set(items),{'Different: 48210033','Only in Channel manager: 48210040','Duplicate key in PMS: 48210031'})
        only=items['Only in Channel manager: 48210040']
        self.assertEqual((only['priority'],only['category'],only['owner'],only['source'],only['status']),('high','reconciliation','lis-desk','crosscheck','open'))
        different=items['Different: 48210033']
        self.assertEqual(different['priority'],'normal'); self.assertIn('PMS: 1480.00',different['detail']); self.assertIn('Difference: 40',different['detail'])
    def test_repeated_import_creates_nothing(self):
        self.imported()
        again=self.imported(actor=self.manager); self.assertEqual((again['created'],again['skipped']),([],3))
        self.assertEqual(len(self.view()['items']),3)
    def test_partial_overlap_creates_only_new_rows(self):
        self.imported(rows=self.rows(2))
        result=self.imported(); self.assertEqual((len(result['created']),result['skipped']),(1,2))
    def test_resolved_exception_is_not_recreated_by_a_later_import(self):
        hid=self.imported(rows=self.rows(1))['created'][0]
        self.update(hid,status='resolved',resolution='Rate corrected in the channel manager')
        self.assertEqual(self.imported(rows=self.rows(1))['skipped'],1)
    def test_import_owner_can_be_assigned(self):
        self.imported(owner='lis-manager'); self.assertEqual({i['owner'] for i in self.view()['items']},{'lis-manager'})
        self.fault('invalid_owner',self.imported,rows=self.rows(1),owner='lis-concierge')
    def test_import_validation_and_row_limit(self):
        row=self.rows(1)[0]
        self.fault('invalid_rows',self.imported,rows=[row|{'key':str(n)} for n in range(51)])
        self.fault('invalid_rows',self.imported,rows=[row|{'exception':'Looks fine'}])
        self.fault('invalid_rows',self.imported,rows=[row|{'exception':'Differently labelled'}])
        self.fault('invalid_fields',self.imported,rows=[row|{'owner':'mel-manager'}])
        self.fault('invalid_value',self.imported,rows=[row|{'value_a':'x'*201}])
        self.fault('unsupported_source',handover.import_exceptions,self.s,self.staff,{'source':'spreadsheet','label_a':'A','label_b':'B','rows':[row]})
        self.fault('invalid_rows',handover.import_exceptions,self.s,self.staff,{'source':'crosscheck','label_a':'A','label_b':'B','rows':[]})
        self.assertEqual(self.view()['items'],[])
    def test_import_rolls_back_as_a_whole_on_storage_failure(self):
        with self.s.tx() as db:
            db.execute("CREATE TRIGGER fail_import BEFORE INSERT ON audit WHEN NEW.action='handover.imported' BEGIN SELECT RAISE(ABORT,'disk failure simulation'); END")
        with self.assertRaises(sqlite3.IntegrityError): self.imported()
        self.assertEqual(self.view()['items'],[]); self.assertEqual(self.view()['history'],[])


class Boundaries(Base):
    def test_agent_identities_cannot_read_or_write_handover(self):
        hid=self.item(); sid=handover.submit(self.s,self.staff,{'note':'','idempotency_key':'s'})['id']
        for actor in (self.agent,self.upsell):
            view=self.view(actor); self.assertEqual((view['items'],view['history'],view['shifts'],view['people']),([],[],[],[]))
            self.fault('forbidden',self.item,actor=actor,key='agent')
            self.fault('forbidden',handover.update_item,self.s,actor,hid,{'version':1,'status':'in_progress'})
            self.fault('forbidden',self.imported,actor=actor)
            self.fault('forbidden',handover.submit,self.s,actor,{'note':'','idempotency_key':'x'})
            self.fault('forbidden',handover.acknowledge,self.s,actor,sid)
    def test_property_isolation(self):
        hid=self.item(); sid=handover.submit(self.s,self.staff,{'note':'Lisboa only','idempotency_key':'s'})['id']
        view=self.view(self.mel); self.assertEqual((view['items'],view['shifts']),([],[]))
        self.assertEqual([p['id'] for p in view['people']],['mel-desk','mel-manager'])
        self.fault('not_found',handover.update_item,self.s,self.mel,hid,{'version':1,'status':'in_progress'})
        self.fault('not_found',handover.acknowledge,self.s,self.mel,sid)
        self.assertEqual(self.imported(actor=self.mel)['skipped'],0)
        self.assertEqual(len(self.view()['items']),1)
    def test_spoofed_actor_role_is_ignored(self):
        self.fault('forbidden',self.item,actor={'id':'lis-concierge','property_id':'LIS','role':'manager'})
        self.fault('forbidden',self.item,actor={'id':'lis-desk','property_id':'MEL','role':'staff'})
    def test_disabled_account_loses_handover_access(self):
        hid=self.item()
        with self.s.tx() as db: db.execute("UPDATE users SET active=0 WHERE id='lis-desk'")
        self.fault('forbidden',handover.update_item,self.s,self.staff,hid,{'version':1,'status':'in_progress'})
    def test_audit_chain_stays_valid_and_carries_no_free_text(self):
        hid=self.item(title='Guest Alex Morgan disputes minibar',detail='Private detail'); self.update(hid,note='Spoke to the guest')
        self.imported(); handover.acknowledge(self.s,self.manager,handover.submit(self.s,self.staff,{'note':'Sensitive note','idempotency_key':'s'})['id'])
        audit=self.s.audit_export(self.manager); self.assertTrue(audit['valid'])
        actions=[e['action'] for e in audit['entries']]
        for expected in ('handover.item.created','handover.item.updated','handover.imported','handover.submitted','handover.acknowledged'): self.assertIn(expected,actions)
        ledger=json.dumps(audit['entries'])
        for private in ('Alex Morgan','Private detail','Spoke to the guest','Sensitive note','48210033'): self.assertNotIn(private,ledger)
    def test_existing_database_gains_handover_tables_on_upgrade(self):
        with self.s.tx() as db:
            for table in ('handover_history','handover_items','handovers'): db.execute(f'DROP TABLE {table}')
        self.s=Store(self.tmp.name,clock=lambda:self.now)
        self.assertEqual(self.view()['items'],[]); self.item()
        self.assertEqual(self.reservation()['checkout'],11)


class HandoverHTTP(Base):
    def setUp(self):
        super().setUp(); self.server=Server(('127.0.0.1',0),self.s)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.url=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();super().tearDown()
    def call(self,path,data=None,token=None):
        headers={'Content-Type':'application/json'}|({'Authorization':'Bearer '+token} if token else {})
        req=urllib.request.Request(self.url+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
        try: response=urllib.request.urlopen(req,timeout=5)
        except urllib.error.HTTPError as e: response=e
        with response: return response.status,json.loads(response.read())
    def login(self,user='lis-desk'): return self.call('/api/login',{'username':user,'password':'Austugal-demo-2026'})[1]['token']
    def test_discrepancy_to_acknowledged_handover_over_http(self):
        staff,manager=self.login(),self.login('lis-manager')
        status,imported=self.call('/api/handover/import',{'source':'crosscheck','label_a':'PMS','label_b':'Channel manager','rows':self.rows()},staff)
        self.assertEqual((status,len(imported['created'])),(200,3))
        status,created=self.call('/api/handover/items',{'title':'Key encoder offline','category':'maintenance','priority':'urgent','owner':'lis-manager','idempotency_key':'http'},staff)
        self.assertEqual(status,200)
        self.assertEqual(self.call('/api/handover/items/'+created['id'],{'version':1,'status':'resolved','resolution':'Encoder restarted and tested'},manager)[0],200)
        status,shift=self.call('/api/handover/shifts',{'note':'Three reconciliation items open','idempotency_key':'http'},staff)
        self.assertEqual((status,shift['open_items']),(200,3))
        self.assertEqual(self.call(f"/api/handover/shifts/{shift['id']}/acknowledge",{},staff),(403,{'error':{'code':'self_acknowledgement','message':'The incoming person must acknowledge a handover, not its author.'}}))
        self.assertEqual(self.call(f"/api/handover/shifts/{shift['id']}/acknowledge",{'approved':True},manager)[0],400)
        self.assertEqual(self.call(f"/api/handover/shifts/{shift['id']}/acknowledge",{},manager)[0],200)
        view=self.call('/api/state',token=manager)[1]['handover']
        self.assertEqual(view['shifts'][0]['status'],'acknowledged'); self.assertEqual(len([i for i in view['items'] if i['status']!='resolved']),3)
    def test_routes_reject_bad_identifiers_agents_and_missing_sessions(self):
        agent=self.login('lis-concierge')
        self.assertEqual(self.call('/api/handover/shifts',{'note':'','idempotency_key':'a'})[0],401)
        self.assertEqual(self.call('/api/handover/shifts',{'note':'','idempotency_key':'a'},agent)[0],403)
        self.assertEqual(self.call('/api/handover/items/H-not-an-id',{'version':1,'status':'in_progress'},self.login())[0],404)
        self.assertEqual(self.call('/api/handover/items/H-000000000000',{'version':1,'status':'in_progress'},self.login())[0],404)
        self.assertEqual(self.call('/api/state',token=agent)[1]['handover']['items'],[])
    def test_largest_allowed_import_fits_the_request_limit(self):
        rows=[{'exception':'Different','key':f'BOOKING-{n:04d}','field':'Total Amount / Gross','value_a':'1480.00','value_b':'1.520,00','difference':'40'} for n in range(50)]
        status,result=self.call('/api/handover/import',{'source':'crosscheck','label_a':'PMS','label_b':'Channel manager','rows':rows},self.login())
        self.assertEqual((status,len(result['created'])),(200,50))
    def test_health_reports_the_release(self):
        self.assertEqual(self.call('/api/health'),(200,{'status':'ok','version':'1.1.0'}))


if __name__=='__main__':
    import unittest; unittest.main()
