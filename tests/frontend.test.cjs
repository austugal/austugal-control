// Unit tests for view generation and client request handling. No browser is launched.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const {webcrypto}=require('node:crypto');
function fixture(){
 const elements=new Map();
 const element=selector=>{if(!elements.has(selector))elements.set(selector,{textContent:'',innerHTML:'',hidden:false,className:'',value:'',addEventListener(){},focus(){},classList:{toggle(){}},setAttribute(){}});return elements.get(selector);};
 const calls=[];
 const context=vm.createContext({document:{querySelector:element,querySelectorAll:()=>[],addEventListener(){}},crypto:webcrypto,Uint8Array,Intl,Date,setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{calls.push({url,options});return {ok:true,status:200,json:async()=>({demo:false})};}});
 vm.runInContext(fs.readFileSync('static/app.js','utf8'),context);
 vm.runInContext(`state={user:{id:'lis-desk',role:'staff'},property:{id:'LIS',name:'Austugal Lisboa',currency:'EUR',paused:0,max_checkout:16,checkout_fee:2500,policy_version:1},reservations:[{id:'R1001',guest:'Test Guest',room:'101',category:'classic',checkout:11,version:1,status:'in_house'}],rooms:[{id:'101',category:'classic',ready:1,version:1},{id:'201',category:'suite',ready:1,version:1}],proposals:[],tasks:[],events:[],handover:{items:[],history:[],shifts:[],people:[{id:'lis-desk',role:'staff'},{id:'lis-manager',role:'manager'}],categories:['reconciliation','reservations','payments','guest','maintenance','supplier','stock','other'],priorities:['low','normal','high','urgent'],now:1000}};`,context);
 return {context,element,calls,eval:code=>vm.runInContext(code,context)};
}
test('all seven views render for every supported role',()=>{
 const f=fixture();
 for(const role of ['staff','manager','guest_agent','upsell_agent'])for(const view of ['overview','requests','handover','operations','assistant','controls','audit']){
  f.eval(`state.user.role='${role}';view='${view}';render()`);
  assert.match(f.element('#main').innerHTML,/<h1>/);
 }
});
test('untrusted guest names and task text are escaped',()=>{
 const f=fixture();f.eval(`state.reservations[0].guest='<img src=x onerror=alert(1)>';state.tasks=[{id:'T-x',category:'housekeeping',reservation_id:'R1001',description:'<script>bad()</script>',status:'open',version:1}];view='operations';render()`);
 const html=f.element('#main').innerHTML;
 assert(!html.includes('<script>'));assert(!html.includes('<img'));assert(html.includes('&lt;script&gt;'));assert(html.includes('&lt;img'));
});
test('staff cannot see review or execute controls',()=>{
 const f=fixture();f.eval(`state.proposals=[{id:'P-a',kind:'late_checkout',reservation_id:'R1001',actor:'lis-concierge',payload:{hour:14},status:'approved',effective_status:'approved',created:1,expires:2,base_version:1,policy_version:1}];`);
 assert(!f.eval('requestList()').includes('data-execute'));
 f.eval("state.user.role='manager'");assert(f.eval('requestList()').includes('data-execute'));
});
test('own manager proposal has no self-review control',()=>{
 const f=fixture();f.eval(`state.user={id:'lis-manager',role:'manager'};state.proposals=[{id:'P-a',kind:'late_checkout',reservation_id:'R1001',actor:'lis-manager',payload:{hour:14},status:'pending',effective_status:'pending',created:1,expires:2,base_version:1,policy_version:1}];`);
 assert(!f.eval('requestList()').includes('data-review'));
});
test('action forms reflect agent permissions',()=>{
 const f=fixture();f.eval("state.user.role='upsell_agent'");let html=f.eval('actionForm()');assert(html.includes('room_upgrade'));assert(!html.includes('value="late_checkout"'));
 f.eval("state.user.role='guest_agent'");html=f.eval('actionForm()');assert(!html.includes('room_upgrade'));assert(html.includes('service_task'));
});
test('request keys work without secure-context randomUUID',()=>{
 const f=fixture();const values=new Set(Array.from({length:100},()=>f.eval('requestKey()')));assert.equal(values.size,100);assert.match([...values][0],/^[a-f0-9]{32}$/);
});
test('session reset removes cached audit and proposal data',()=>{
 const f=fixture();f.eval("token='old';auditResult={entries:[{property_id:'LIS'}]};draft={kind:'late_checkout'};pendingRequest={key:'x'};clearSession()");
 assert.equal(f.eval('token'),'');assert.equal(f.eval('state'),null);assert.equal(f.eval('auditResult'),null);assert.equal(f.eval('draft'),null);assert.equal(f.eval('pendingRequest'),null);
});
test('client rejects a stale response after account switch',async()=>{
 const f=fixture();let release;
 f.context.fetch=()=>new Promise(resolve=>{release=()=>resolve({ok:true,status:200,json:async()=>({property:'old'})});});
 f.eval("token='old'");const pending=f.eval("api('/state')");f.eval("token='new'");release();await assert.rejects(pending,/session changed/);
});
test('failed submission keeps the idempotency key for retry',async()=>{
 const f=fixture();f.context.fetch=async()=>{throw new Error('connection lost');};
 const body="{kind:'late_checkout',reservation_id:'R1001',payload:{hour:14}}";
 await assert.rejects(f.eval(`submitProposal(${body})`));const first=f.eval('pendingRequest.key');
 await assert.rejects(f.eval(`submitProposal(${body})`));assert.equal(f.eval('pendingRequest.key'),first);
});
test('fee display uses integer minor units and property currency',()=>{
 const f=fixture();assert.equal(f.eval('money(7500)'),'€75.00');f.eval("state.property.currency='AUD'");assert.match(f.eval('money(7500)'),/75.00/);
});
const item=(extra={})=>({id:'H-aaaaaaaaaaaa',title:'OTA booking missing in PMS',detail:'Guest arrives tonight',category:'reservations',priority:'high',location:'Front desk',owner:'lis-desk',due:null,status:'open',version:1,source:'manual',created:900,created_by:'lis-desk',resolution:null,resolved_by:null,resolved_at:null,...extra});
test('handover item text, notes and history are escaped',()=>{
 const f=fixture();f.context.item=item({title:'<img src=x onerror=alert(1)>',detail:'<script>bad()</script>',location:'<b>desk</b>'});
 f.eval(`state.handover.items=[item];state.handover.history=[{seq:1,item_id:item.id,actor:'lis-desk',action:'note',detail:{text:'<script>note()</script>'},created:950}];state.handover.shifts=[{id:'S-aaaaaaaaaaaa',from_user:'lis-manager',note:'<script>shift()</script>',items:[],status:'pending',created:960,acknowledged_by:null,acknowledged_at:null}];view='handover';render()`);
 const html=f.element('#main').innerHTML;
 assert(!html.includes('<script>'));assert(!html.includes('<img'));assert(!html.includes('<b>desk'));assert(html.includes('&lt;script&gt;note()'));assert(html.includes('&lt;script&gt;shift()'));
});
test('agents see no handover data or controls',()=>{
 const f=fixture();f.context.item=item();
 for(const role of ['guest_agent','upsell_agent']){f.eval(`state.user.role='${role}';state.handover.items=[item];view='handover'`);const html=f.eval('handover()');assert(html.includes('restricted'));assert(!html.includes('OTA booking'));assert(!html.includes('<form'));}
});
test('author cannot acknowledge own handover and others can',()=>{
 const f=fixture();f.eval(`state.handover.shifts=[{id:'S-aaaaaaaaaaaa',from_user:'lis-desk',note:'',items:[{id:'H-a'}],status:'pending',created:960,acknowledged_by:null,acknowledged_at:null}]`);
 assert(!f.eval('shiftList()').includes('data-acknowledge'));
 f.eval("state.user={id:'lis-manager',role:'manager'}");assert(f.eval('shiftList()').includes('data-acknowledge="S-aaaaaaaaaaaa"'));
 f.eval("state.handover.shifts[0].status='superseded'");assert(!f.eval('shiftList()').includes('data-acknowledge'));
});
test('only a manager is offered reopen, and resolved items lose edit fields',()=>{
 const f=fixture();f.context.item=item({status:'resolved',resolution:'Fixed',resolved_by:'lis-desk',resolved_at:990,version:2});
 let html=f.eval('itemCard(item)');assert(!html.includes('value="reopen"'));assert(!html.includes('name="owner"'));assert(html.includes('value="note"'));
 f.eval("state.user={id:'lis-manager',role:'manager'}");html=f.eval('itemCard(item)');assert(html.includes('value="reopen"'));
 f.context.item=item();html=f.eval('itemCard(item)');assert(html.includes('value="resolve"'));assert(html.includes('value="start"'));assert(html.includes('data-version="1"'));
});
test('filters cover status, overdue, priority, owner, category and search',()=>{
 const f=fixture();f.context.items=[item(),item({id:'H-bbbbbbbbbbbb',title:'Refund pending',category:'payments',priority:'urgent',owner:'lis-manager',due:500}),item({id:'H-cccccccccccc',title:'Terminal fault',status:'resolved',priority:'low',due:500})];
 f.eval('state.handover.items=items');const ids=code=>{f.eval(code);return f.eval('filteredItems().map(i=>i.id).join()');};
 assert.equal(ids('hf=blankFilters()'),'H-aaaaaaaaaaaa,H-bbbbbbbbbbbb');
 assert.equal(ids("hf.status='overdue'"),'H-bbbbbbbbbbbb');
 assert.equal(ids("hf.status='resolved'"),'H-cccccccccccc');
 assert.equal(ids("hf=blankFilters();hf.status='';hf.priority='low'"),'H-cccccccccccc');
 assert.equal(ids("hf=blankFilters();hf.owner='lis-manager'"),'H-bbbbbbbbbbbb');
 assert.equal(ids("hf=blankFilters();hf.category='reservations'"),'H-aaaaaaaaaaaa');
 assert.equal(ids("hf=blankFilters();hf.q='REFUND'"),'H-bbbbbbbbbbbb');
 assert.equal(ids("hf=blankFilters();hf.q='no such text'"),'');
});
test('Crosscheck exceptions file is parsed with its system labels',()=>{
 const f=fixture();f.context.csv='﻿Exception,Key,Field,PMS value,Channel manager value,Difference\r\nDifferent,48210033,Total Amount / Gross,1480.00,"1.520,00",40\r\nOnly in Channel manager,48210040,,,,\r\nDuplicate key in PMS,48210031,row 7,,,\r\nUnknown,1,,,,\r\n';
 const parsed=JSON.parse(f.eval('JSON.stringify(parseExceptions(csv))'));
 assert.equal(parsed.label_a,'PMS');assert.equal(parsed.label_b,'Channel manager');assert.equal(parsed.rows.length,3);
 assert.deepEqual(parsed.rows[0],{exception:'Different',key:'48210033',field:'Total Amount / Gross',value_a:'1480.00',value_b:'1.520,00',difference:'40'});
 assert.throws(()=>f.eval("parseExceptions('Name,Amount\\nA,1')"),/not a Crosscheck/);
 assert.throws(()=>f.eval("parseExceptions('Exception,Key,Field,A value,B value,Difference\\n')"),/no exceptions/);
});
test('item update sends only changed fields with the item version',async()=>{
 const f=fixture();f.context.item=item();f.eval("token='t';state.handover.items=[item]");f.calls.length=0;
 f.context.form={dataset:{item:'H-aaaaaaaaaaaa',version:'1'}};
 await assert.rejects(f.eval("updateItem(form,{owner:'lis-desk',priority:'high',due:'',text:''},'save')"),/Nothing to change/);
 await assert.rejects(f.eval("updateItem(form,{owner:'lis-desk',priority:'high',due:'',text:' '},'resolve')"),/how the item was resolved/);
 assert.equal(f.calls.length,0);
 await f.eval("updateItem(form,{owner:'lis-manager',priority:'high',due:'',text:'Escalated'},'start')").catch(()=>{});
 const sent=f.calls.find(c=>c.url==='/api/handover/items/H-aaaaaaaaaaaa');
 assert.deepEqual(JSON.parse(sent.options.body),{version:1,owner:'lis-manager',status:'in_progress',note:'Escalated'});
});
test('metrics count open, overdue and urgent items',()=>{
 const f=fixture();f.context.items=[item({due:500}),item({id:'H-bbbbbbbbbbbb',priority:'low'}),item({id:'H-cccccccccccc',status:'resolved',due:500})];
 f.eval("state.handover.items=items;view='handover';render()");const html=f.element('#main').innerHTML;
 assert.match(html,/Open items<\/span><strong>02/);assert.match(html,/Overdue<\/span><strong>01/);assert.match(html,/High or urgent<\/span><strong>01/);assert.match(html,/Hand over 2 open items/);
});
test('an inactive owner stays selected and a second-precise due time is not changed by an unrelated save',async()=>{
 const f=fixture();f.context.item=item({owner:'lis-former',due:1800003637});f.eval("token='t';state.handover.items=[item]");
 const html=f.eval('itemCard(item)');assert.match(html,/<option value="lis-former" selected>lis-former · no longer active<\/option>/);
 f.context.form={dataset:{item:'H-aaaaaaaaaaaa',version:'1'}};f.calls.length=0;
 await f.eval("updateItem(form,{owner:'lis-former',priority:'high',due:localInput(item.due),text:'Still waiting'},'save')").catch(()=>{});
 assert.deepEqual(JSON.parse(f.calls.find(c=>c.url.includes('/handover/items/')).options.body),{version:1,note:'Still waiting'});
 const g=fixture();g.context.item=item({owner:'lis-former',due:1800003637});g.eval("token='t';state.handover.items=[item]");g.context.form=f.context.form;g.calls.length=0;
 await g.eval("updateItem(form,{owner:'lis-former',priority:'high',due:'',text:''},'save')").catch(()=>{});
 assert.deepEqual(JSON.parse(g.calls.find(c=>c.url.includes('/handover/items/')).options.body),{version:1,due:null});
});
