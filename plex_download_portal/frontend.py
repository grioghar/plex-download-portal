"""Inline single-page frontend (CSS + HTML/JS)."""

# ----------------------------------------------------------------------------- frontend
CSS = """
:root{--bg:#0b1220;--card:#0e1830;--bd:#243049;--mut:#64748b;--fg:#e2e8f0;--plex:#e5a00d;
--ok:#16a34a;--warn:#f59e0b;--bad:#ef4444;--accent:#7dd3fc}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:16px}
a{color:var(--accent)}.mut{color:var(--mut);font-size:12px}
.btn{background:var(--plex);color:#1b1b1b;font-weight:700;border:0;border-radius:8px;
padding:7px 13px;cursor:pointer;text-decoration:none;display:inline-block;font-size:13px}
.btn.sec{background:#1e293b;color:var(--fg)}.btn.bad{background:var(--bad);color:#fff}
.btn.ok{background:var(--ok);color:#fff}.btn:disabled{opacity:.5;cursor:not-allowed}
.bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.bar h2{margin:0;font-size:18px}
.tabs{display:flex;gap:6px;margin:14px 0;flex-wrap:wrap}
.tab{padding:6px 12px;border:1px solid var(--bd);border-radius:8px;cursor:pointer;background:var(--card)}
.tab.on{background:var(--plex);color:#1b1b1b;font-weight:700;border-color:var(--plex)}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:12px 14px;margin:10px 0}
input[type=text],input[type=search]{width:100%;background:#0b1220;border:1px solid var(--bd);color:var(--fg);
border-radius:8px;padding:9px;font-size:14px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--bd);vertical-align:top}
th{color:var(--mut);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.04em}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:700}
.s-pending{background:#3b2f0e;color:#fbbf24}.s-approved{background:#0e3b2f;color:#34d399}
.s-grabbed,.s-downloading{background:#0e2a3b;color:#7dd3fc}
.s-completed{background:#0e3b1a;color:#4ade80}.s-denied,.s-failed{background:#3b0e16;color:#fca5a5}
.quota{height:8px;background:#0b1220;border:1px solid var(--bd);border-radius:6px;overflow:hidden;margin:6px 0}
.quota>span{display:block;height:100%;background:var(--plex)}
.files li{margin:4px 0}.row-act{white-space:nowrap}
.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#16a34a;color:#fff;
padding:9px 18px;border-radius:8px;opacity:0;transition:.3s;z-index:99}
.toast.bad{background:var(--bad)}
.center{max-width:460px;margin:8vh auto;text-align:center}
"""

PAGE = """<!doctype html><html><head><meta charset=utf-8>
<title>Grio Downloads</title><meta name=viewport content="width=device-width,initial-scale=1">
<style>__CSS__</style></head>
<body><div class=wrap id=app></div><div class=toast id=toast></div>
<script>
const $=(h)=>{const t=document.createElement('template');t.innerHTML=h.trim();return t.content.firstChild;};
const api=(p,m='GET',b)=>fetch(p,{method:m,credentials:'include',
  headers:b?{'Content-Type':'application/json'}:{},body:b?JSON.stringify(b):undefined})
  .then(async r=>{const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.error||('HTTP '+r.status));return j;});
const E=(s)=>(s==null?'':String(s)).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function fmtSize(n){n=+n||0;const u=['B','KB','MB','GB','TB'];let i=0;while(n>=1024&&i<4){n/=1024;i++;}
  return (i===0?n:n.toFixed(1))+' '+u[i];}
function when(t){return t?new Date(t*1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'—';}
function toast(m,bad){const t=document.getElementById('toast');t.textContent=m;t.className='toast'+(bad?' bad':'');
  t.style.opacity=1;setTimeout(()=>t.style.opacity=0,2600);}
let ME={auth:false},TAB='search';

async function boot(){
  try{ME=await api('/api/me');}catch(e){ME={auth:false};}
  if(!ME.auth)return renderLogin();
  if(ME.blocked)return renderBlocked();
  const path=location.pathname;
  if(path.startsWith('/admin')&&ME.admin)TAB=path==='/admin/audit'?'audit':'pending';
  render();
}
function renderLogin(){
  document.getElementById('app').innerHTML=
   '<div class=center><h2>⬇️ Grio Downloads</h2>'+
   '<p class=mut>Sign in with your Plex account to search and request downloads.</p>'+
   '<a class=btn target=_top href="/login?rd=/">Sign in with Plex</a></div>';
}
function renderBlocked(){
  document.getElementById('app').innerHTML=
   '<div class=center><h2>Access blocked</h2>'+
   '<p class=mut>Your download access has been blocked by the admin.</p>'+
   '<a class="btn sec" href=/logout>Log out</a></div>';
}
function header(){
  let tabs='<div class=tab data-t=search>Search</div><div class=tab data-t=my>My Downloads</div>';
  if(ME.admin)tabs+='<div class=tab data-t=pending>Pending</div>'+
    '<div class=tab data-t=users>Users</div><div class=tab data-t=audit>Audit</div>';
  return '<div class=bar><h2>⬇️ Grio Downloads</h2><span style="margin-left:auto"></span>'+
    '<span class=mut>'+E(ME.name)+(ME.admin?' · admin':'')+'</span>'+
    '<a class="btn sec" href=/logout>Log out</a></div>'+
    '<div class=tabs>'+tabs+'</div><div id=view></div>';
}
function render(){
  const app=document.getElementById('app');
  app.innerHTML=header();
  app.querySelectorAll('.tab').forEach(el=>{
    if(el.dataset.t===TAB)el.classList.add('on');
    el.onclick=()=>{TAB=el.dataset.t;
      history.replaceState(null,'',TAB==='pending'?'/admin':TAB==='audit'?'/admin/audit':'/');
      render();};
  });
  ({search:viewSearch,my:viewMy,pending:viewPending,users:viewUsers,audit:viewAudit}[TAB]||viewSearch)();
}

function quotaBar(used,gb){
  const pct=Math.min(100,100*used/(gb*1073741824));
  return '<div class=mut>Quota: '+fmtSize(used)+' / '+gb+' GB used</div>'+
    '<div class=quota><span style="width:'+pct+'%"></span></div>';
}

function viewSearch(){
  const v=document.getElementById('view');
  v.innerHTML='<div class=card>'+quotaBar(ME.used_bytes,ME.quota_gb)+
    (ME.require_approval?'<div class=mut>Requests require admin approval before downloading.</div>':'')+
    '<div class=bar style="margin-top:8px"><input type=search id=q placeholder="Search for a release…" autofocus>'+
    '<button class=btn id=go>Search</button></div></div><div id=results></div>';
  const run=async()=>{
    const q=document.getElementById('q').value.trim();if(!q)return;
    const res=document.getElementById('results');res.innerHTML='<div class=mut>Searching…</div>';
    try{const{results}=await api('/api/search?q='+encodeURIComponent(q));
      if(!results.length){res.innerHTML='<div class=card mut>No results.</div>';return;}
      res.innerHTML='<div class=card><table><thead><tr><th>Title</th><th>Size</th>'+
        '<th>Indexer</th><th>Seeders</th><th>Type</th><th></th></tr></thead><tbody></tbody></table></div>';
      const tb=res.querySelector('tbody');
      results.forEach(r=>{
        const tr=$('<tr></tr>');
        tr.innerHTML='<td>'+E(r.title)+'<div class=mut>'+E((r.categories||[]).join(', '))+'</div></td>'+
          '<td>'+fmtSize(r.size)+'</td><td>'+E(r.indexer)+'</td>'+
          '<td>'+(r.seeders==null?'—':r.seeders)+'</td><td>'+E(r.protocol)+'</td>'+
          '<td class=row-act></td>';
        const btn=$('<button class=btn>Request</button>');
        btn.onclick=async()=>{btn.disabled=true;
          try{const out=await api('/api/request','POST',{guid:r.guid,indexerId:r.indexerId,
              title:r.title,size:r.size,protocol:r.protocol,indexer:r.indexer,seeders:r.seeders});
            toast(out.message||'Requested');btn.textContent=out.status==='pending'?'Pending':'Requested';
            ME=await api('/api/me');
          }catch(e){toast(e.message,true);btn.disabled=false;}
        };
        tr.querySelector('.row-act').append(btn);tb.append(tr);
      });
    }catch(e){res.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
  };
  document.getElementById('go').onclick=run;
  document.getElementById('q').addEventListener('keydown',e=>{if(e.key==='Enter')run();});
}

async function viewMy(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{downloads,used_bytes,quota_gb}=await api('/api/my');
    let h='<div class=card>'+quotaBar(used_bytes,quota_gb)+'</div><div class=card><table>'+
      '<thead><tr><th>Title</th><th>Size</th><th>Status</th><th>Requested</th><th>Access</th></tr></thead><tbody>';
    if(!downloads.length)h+='<tr><td colspan=5 class=mut>No downloads yet — search and request something.</td></tr>';
    downloads.forEach(d=>{
      const link=d.link?'<a href="'+E(d.link)+'" target=_blank>open ↗</a>':'<span class=mut>—</span>';
      h+='<tr><td>'+E(d.title)+'</td><td>'+fmtSize(d.size_bytes)+'</td>'+
        '<td><span class="pill s-'+E(d.status)+'">'+E(d.status)+'</span></td>'+
        '<td class=mut>'+when(d.created_at)+'</td><td>'+link+'</td></tr>';
    });
    v.innerHTML=h+'</tbody></table></div>';
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

async function viewPending(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{pending}=await api('/api/pending');
    let h='<div class=card><table><thead><tr><th>User</th><th>Title</th><th>Size</th>'+
      '<th>Type</th><th>Indexer</th><th></th></tr></thead><tbody>';
    if(!pending.length)h+='<tr><td colspan=6 class=mut>No pending requests.</td></tr>';
    v.innerHTML=h+'</tbody></table></div>';
    const tb=v.querySelector('tbody');
    pending.forEach(p=>{
      const tr=$('<tr></tr>');
      tr.innerHTML='<td>'+E(p.user_name)+'</td><td>'+E(p.title)+'</td><td>'+fmtSize(p.size_bytes)+
        '</td><td>'+E(p.protocol)+'</td><td>'+E(p.indexer)+'</td><td class=row-act></td>';
      const ok=$('<button class="btn ok">Approve</button>'),no=$('<button class="btn bad">Deny</button>');
      ok.onclick=async()=>{try{await api('/api/approve','POST',{id:p.id});toast('Approved');viewPending();}catch(e){toast(e.message,true);}};
      no.onclick=async()=>{try{await api('/api/deny','POST',{id:p.id});toast('Denied');viewPending();}catch(e){toast(e.message,true);}};
      const cell=tr.querySelector('.row-act');cell.append(ok,document.createTextNode(' '),no);tb.append(tr);
    });
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

async function viewUsers(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{users,quota_gb}=await api('/api/users');
    let h='<div class=card><table><thead><tr><th>User</th><th>Plex ID</th><th>Requests</th>'+
      '<th>Active</th><th>Status</th><th></th></tr></thead><tbody>';
    v.innerHTML=h+'</tbody></table></div>';
    const tb=v.querySelector('tbody');
    users.forEach(u=>{
      const tr=$('<tr></tr>');
      tr.innerHTML='<td>'+E(u.name)+'<div class=mut>'+E(u.email||'')+'</div></td>'+
        '<td class=mut>'+E(u.plex_id)+'</td><td>'+u.req_count+'</td>'+
        '<td>'+fmtSize(u.active_bytes)+' / '+quota_gb+'GB</td>'+
        '<td>'+(u.blocked?'<span class="pill s-denied">blocked</span>':'<span class="pill s-completed">ok</span>')+'</td>'+
        '<td class=row-act></td>';
      const b=$('<button class="btn '+(u.blocked?'ok':'bad')+'">'+(u.blocked?'Unblock':'Block')+'</button>');
      b.onclick=async()=>{try{await api('/api/block','POST',{plex_id:u.plex_id,blocked:u.blocked?0:1});
        toast(u.blocked?'Unblocked':'Blocked');viewUsers();}catch(e){toast(e.message,true);}};
      const al=$('<a class="btn sec" href="#">Audit</a>');al.onclick=(e)=>{e.preventDefault();
        TAB='audit';AUDIT_USER=u.plex_id;history.replaceState(null,'','/admin/audit');render();};
      const cell=tr.querySelector('.row-act');cell.append(b,document.createTextNode(' '),al);tb.append(tr);
    });
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

let AUDIT_USER='';
async function viewAudit(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{audit}=await api('/api/audit'+(AUDIT_USER?'?user='+encodeURIComponent(AUDIT_USER):''));
    let h='<div class=card><div class=bar>'+
      '<input type=text id=fu placeholder="Filter by Plex ID" value="'+E(AUDIT_USER)+'" style="max-width:240px">'+
      '<button class="btn sec" id=ff>Filter</button>'+
      (AUDIT_USER?'<button class="btn sec" id=fc>Clear</button>':'')+'</div></div>'+
      '<div class=card><table><thead><tr><th>When</th><th>User</th><th>Event</th><th>Detail</th></tr></thead><tbody>';
    if(!audit.length)h+='<tr><td colspan=4 class=mut>No events.</td></tr>';
    audit.forEach(a=>{h+='<tr><td class=mut>'+when(a.ts)+'</td><td>'+E(a.user_name||a.plex_id)+
      '</td><td><span class=pill style="background:#1e293b;color:#cbd5e1">'+E(a.event)+'</span></td>'+
      '<td>'+E(a.detail)+'</td></tr>';});
    v.innerHTML=h+'</tbody></table></div>';
    document.getElementById('ff').onclick=()=>{AUDIT_USER=document.getElementById('fu').value.trim();viewAudit();};
    if(document.getElementById('fc'))document.getElementById('fc').onclick=()=>{AUDIT_USER='';viewAudit();};
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}
boot();
</script></body></html>"""
PAGE = PAGE.replace("__CSS__", CSS)
