/* eTMF v2 兼容层（阶段 3）
 * 保留 v1.27 页面和操作习惯，把数据来源换成新服务：
 *   - 登录：/api/auth/login（HttpOnly Cookie + CSRF），不再在浏览器保存 MxsDoc 授权码和密码
 *   - 文件：/api/fs/*（列表、上传、替换、下载、预览、删除、重命名、元数据与审批），权限由服务端判断
 *   - 共享数据：/api/state 由服务端按当前账号权限生成，项目/中心/角色/文件元数据以数据库为准
 *   - 项目/中心/角色配置：在 admin.html 管理
 * 本文件由 tools/build_frontend.py 注入到页面末尾。 */
(function(){
'use strict';
var ME = null;
var CSRF = '';
var IS_ADMIN = false;
var REAUTH_SHOWN = false;
var SESSION_TOKEN = 'etmf-v2-session';
var KEEP_ON_LOGOUT = ['etmf_cfg', 'etmf_sidebar_w', 'etmf_tree_w', 'etmf_login_remember_v1', 'etmf_index_rebuild_v17', 'etmf_v2_last_user'];   // 页面里很多地方用 S.cfg.authCode 判断“已登录”，这里放一个占位值

function qs(o){
    return Object.keys(o).filter(function(k){ return o[k]!==undefined && o[k]!==null && o[k]!==''; })
        .map(function(k){ return encodeURIComponent(k)+'='+encodeURIComponent(o[k]); }).join('&');
}
function opId(){ return 'op-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,10)+Math.random().toString(36).slice(2,10); }
function dirOf(f){ return String((f && f.path) || S.currentPath || '').replace(/\/+$/,'') || '/'; }

async function call(method, url, body, opts){
    opts = opts || {};
    var headers = {};
    var init = {method:method, credentials:'same-origin', headers:headers, cache:'no-store'};
    if (body !== undefined && body !== null){
        if (opts.raw){ init.body = body; headers['Content-Type'] = 'application/octet-stream'; }
        else { init.body = JSON.stringify(body); headers['Content-Type'] = 'application/json'; }
    }
    if (method !== 'GET' && CSRF) headers['X-CSRF-Token'] = CSRF;
    var r;
    try { r = await fetch(url, init); }
    catch(e){ return {ok:false, status:0, code:'network', message:'无法连接 eTMF 服务器，请检查网络后重试'}; }
    var data = null;
    try { data = await r.json(); } catch(e){ data = null; }
    if (r.ok) return {ok:true, status:r.status, data:data && data.data !== undefined ? data.data : data};
    var err = (data && data.error) || {};
    var res = {ok:false, status:r.status, code:err.code||'', message:err.message||('服务器返回 HTTP '+r.status), current:err.current};
    if (r.status === 401 && !opts.noReauth) Compat.reauth(res);
    return res;
}
function fail(res){ return {status:'fail', msgInfo:res.message, code:res.code, httpStatus:res.status}; }

var Compat = window.EtmfCompat = {
    call: call,
    me: function(){ return ME; },
    reauth: function(res){
        if (!S.cfg.authCode || REAUTH_SHOWN) return;
        REAUTH_SHOWN = true;
        S.cfg.authCode = '';
        try { updateConnDisp(); setHeaderUser(); } catch(e){}
        try { showLoginPage(); showLoginError(res.code === 'mx_reauth' ? res.message : '登录已过期，请重新登录'); } catch(e){}
        if (ME && el('loginUser')) el('loginUser').value = ME.account;
    },
    applyLocal: function(key, value){
        SharedState._applying = true;
        try { if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value); }
        finally { SharedState._applying = false; }
    },
    clearShared: function(){
        SharedState._applying = true;
        try {
            for (var i = localStorage.length - 1; i >= 0; i--){
                var k = localStorage.key(i);
                // 共享数据和各类扫描/统计缓存都清掉（公用电脑上下一个人看不到）；只留界面布局等无关设置
                if (k && k.indexOf('etmf_') === 0 && KEEP_ON_LOGOUT.indexOf(k) < 0) localStorage.removeItem(k);
            }
        } finally { SharedState._applying = false; }
        try { FileIndex.mem = {}; FileIndex.write({}); } catch(e){}
    },
    // 登录成功后：读取服务端设置，启动共享状态并等第一次同步完成
    afterAuth: async function(me){
        ME = me; CSRF = me.csrf_token || CSRF; IS_ADMIN = !!me.is_admin; REAUTH_SHOWN = false;
        window.ETMF_CSRF = CSRF;
        S.cfg.userName = me.account;
        S.cfg.password = '';
        S.cfg.authCode = SESSION_TOKEN;
        var b = await call('GET', '/api/bootstrap');
        if (b.ok){
            var st = b.data.settings || {};
            if (st.rootPath) S.cfg.rootPath = st.rootPath;
            if (st.serverUrl) S.cfg.serverUrl = st.serverUrl;
            if (st.reposId) S.cfg.reposId = String(st.reposId);
            S.cfg.proxyUrl = '';
            Compat.boot = b.data;
        }
        // 换了账号（上一个人没点退出就关了页面）：先清掉上一个人的本机缓存
        var last = localStorage.getItem('etmf_v2_last_user');
        if (last && last !== me.account) Compat.clearShared();
        try { origSetItem.call(localStorage, 'etmf_v2_last_user', me.account); } catch(e){}
        if (!Compat._stateStarted){ Compat._stateStarted = true; realStateInit(); }
        else { try { await SharedState.pull(true); } catch(e){} }
        try { await SharedState.ready; } catch(e){}
    },
    // 自己刚做完的文件操作：把服务端的变动通知吸收进本地，避免下一次轮询把自己的操作当成“别人改了”再刷新一遍
    absorbFs: async function(pid){
        try {
            var r = await fetch('/api/state', {credentials:'same-origin', cache:'no-store'});
            if (!r.ok) return;
            var data = await r.json();
            var key = FS_SYNC_KEY_PREFIX + pid;
            (data.items || []).forEach(function(it){
                if (it.key === key && localStorage.getItem(key) !== it.value){
                    var ev = null; try { ev = JSON.parse(it.value); } catch(e){}
                    if (ev && ev.by === S.cfg.userName) Compat.applyLocal(key, it.value);
                }
            });
            stateCache.rev = r.headers.get('X-State-Rev') || '';
            stateCache.body = JSON.stringify(data);
        } catch(e){}
    }
};

/* ---------------- 共享状态 ---------------- */
var realStateInit = SharedState.init.bind(SharedState);
var stateCache = {rev:'', body:''};
SharedState.init = function(){};                         // 登录后再启动
SharedState._startEventStream = function(){};            // 新服务不提供 SSE，用 5 秒轮询（数据没变时服务端只回 204）
var origFetch = SharedState._fetch.bind(SharedState);
SharedState._fetch = async function(url, opts){
    opts = opts || {};
    var isGet = url === this.base && (!opts.method || opts.method === 'GET');
    var h = Object.assign({}, opts.headers || {});
    if (CSRF) h['X-CSRF-Token'] = CSRF;
    if (isGet && stateCache.rev && stateCache.body) h['X-If-Rev'] = stateCache.rev;
    var r = await origFetch(url, Object.assign({}, opts, {headers:h, credentials:'same-origin'}));
    if (r.status === 401){ Compat.reauth({code:'unauthorized'}); return r; }
    if (!isGet) return r;
    if (r.status === 204) return new Response(stateCache.body, {status:200, headers:{'Content-Type':'application/json'}});
    if (r.ok){
        var text = await r.text();
        stateCache.rev = r.headers.get('X-State-Rev') || '';
        stateCache.body = text;
        return new Response(text, {status:200, headers:{'Content-Type':'application/json'}});
    }
    return r;
};
// 文件元数据的“按文件名备份”只是旧版在拿不到文件编号时的兜底，新服务总能拿到编号，不再写
var origSetItem = Storage.prototype.setItem;
Storage.prototype.setItem = function(key, value){
    if (this === localStorage && String(key).indexOf('etmf_remark_name:') === 0) return;
    return origSetItem.call(this, key, value);
};
// 文件变动由服务端记录并通知其他人，页面不再自己写通知
window.notifyFsChange = function(projId){ if (projId) Compat.absorbFs(projId); };

/* ---------------- 登录 / 退出 ---------------- */
API.auth = async function(user, pwd){
    var r = await call('POST', '/api/auth/login', {account:user, password:pwd}, {noReauth:true});
    if (!r.ok) return {success:false, message:r.message};
    await Compat.afterAuth(r.data);
    return {success:true};
};
API.checkSession = function(){ return Promise.resolve(!!S.cfg.authCode); };
window.saveRememberedLogin = function(user, password, remember){
    // 只记账号，不在浏览器保存密码
    try {
        if (!remember){ localStorage.removeItem(LOGIN_REMEMBER_KEY); return; }
        localStorage.setItem(LOGIN_REMEMBER_KEY, JSON.stringify({user:user||'', at:new Date().toISOString()}));
    } catch(e){}
};
try {   // 清掉旧版本保存在浏览器里的明文密码
    var rem = JSON.parse(localStorage.getItem(LOGIN_REMEMBER_KEY) || 'null');
    if (rem && rem.pwd){ delete rem.pwd; localStorage.setItem(LOGIN_REMEMBER_KEY, JSON.stringify(rem)); }
} catch(e){}
var origLogout = window.logout;
window.logout = async function(){
    try { await call('POST', '/api/auth/logout', {}, {noReauth:true}); } catch(e){}
    ME = null; CSRF = ''; IS_ADMIN = false;
    // 先停掉后台同步，否则正在进行的同步会把刚清掉的数据又写回来
    try { clearInterval(SharedState._pullTimer); } catch(e){}
    SharedState.enabled = false;
    SharedState._available = false;
    try { origLogout(); } catch(e){}
    Compat.clearShared();
    location.reload();
};
window.isAdmin = function(){ return !!(IS_ADMIN && S.cfg.userName); };

/* ---------------- 项目 / 中心 ---------------- */
window.scanProjects = async function(opts){
    opts = opts || {};
    if (!S.cfg.authCode) return {ok:false, error:'未登录'};
    if (IS_ADMIN && !opts.silent){
        var d = await call('POST', '/api/projects/discover', {});
        if (!d.ok) toast('扫描失败：'+d.message, 'error', 6000);
    }
    try { await SharedState.pull(true); } catch(e){}
    try { loadProjects(); loadSiteRows(); syncSitesFromRows({save:false}); loadRoles(); } catch(e){}
    var sites = 0; (S.projects||[]).forEach(function(p){ sites += (p.sites||[]).length; });
    return {ok:true, projectsFound:(S.projects||[]).length, sitesFound:sites};
};
var origNav = window.nav;
window.nav = function(view){
    if (['projectsetup','sitesetup','rolesetup'].indexOf(view) >= 0){
        location.href = 'admin.html';
        return;
    }
    return origNav(view);
};

/* ---------------- 文件 ---------------- */
function fixItem(x, path){
    if (x.id == null) x.id = x.docId;
    if (!x.path) x.path = path;
    return x;
}
API.req = async function(){ return {status:'fail', msgInfo:'新版 eTMF 不直接访问 MxsDoc'}; };
API.list = async function(path, reposId, strict){
    var p = path || S.cfg.rootPath || '/';
    var r = await call('GET', '/api/fs/list?'+qs({path:p}));
    if (!r.ok){
        if (strict) throw new Error(r.message);
        return [];
    }
    return (r.data || []).map(function(x){ return fixItem(x, p); });
};
API.upload = async function(file, path, reposId, commitMsg, srcName){
    var replace = /^替换: /.test(commitMsg || '');
    var url = '/api/fs/upload?' + qs({path:path||'/', name:file.name, mode:replace?'replace':'new', op:opId(),
        src:srcName || (replace ? '' : file.name)});
    var r = await call('POST', url, file, {raw:true});
    if (!r.ok) return fail(r);
    var d = r.data || {};
    if (d.docId && d.remark) Compat.applyLocal('etmf_remark_'+d.docId, d.remark);
    return {status:'ok', data:d};
};
API.download = async function(f, reposId, purpose){
    var url = '/api/fs/download?' + qs({path:dirOf(f), name:f.name, purpose:purpose||'download'});
    var r;
    try { r = await fetch(url, {credentials:'same-origin'}); }
    catch(e){ throw new Error('无法连接 eTMF 服务器'); }
    if (r.ok) return r;
    var msg = 'HTTP '+r.status;
    try { var j = await r.json(); if (j && j.error) msg = j.error.message; if (r.status === 401) Compat.reauth(j.error||{}); } catch(e){}
    throw new Error(msg);
};
API.getLink = async function(f){
    return '/api/fs/download?' + qs({path:dirOf(f), name:f.name, purpose:'preview'});
};
API.delDoc = async function(f){
    var r = await call('POST', '/api/fs/delete?'+qs({op:opId()}), {path:dirOf(f), name:f.name, type:f.type===2?2:1});
    return r.ok ? {status:'ok', data:r.data} : fail(r);
};
API.rename = async function(f, newName){
    var r = await call('POST', '/api/fs/rename?'+qs({op:opId()}), {path:dirOf(f), name:f.name, new_name:newName, type:f.type===2?2:1});
    return r.ok ? {status:'ok'} : fail(r);
};
API.addDir = async function(path, name){
    var r = await call('POST', '/api/fs/mkdir', {path:path, name:name});
    return r.ok ? {status:'ok'} : fail(r);
};
API.docInfo = async function(f){
    var r = await call('GET', '/api/fs/info?'+qs({path:dirOf(f), name:f.name}));
    if (!r.ok) return null;
    return fixItem(r.data, dirOf(f));
};
API.editRemark = async function(){ return {status:'ok'}; };

/* 元数据 / 审批：提交给服务端，服务端检查权限和版本，返回最新元数据 */
Meta.save = async function(docId, m){
    var path = String(m.path || S.currentPath || '').replace(/\/+$/,'');
    var r = await call('POST', '/api/fs/meta', {path:path, name:m.fileName, meta:m});
    if (!r.ok){
        if (r.status === 409 && r.current){
            // 别人刚改过：把最新状态写回本地，刷新后用户能看到
            var cur = Meta.decode(r.current);
            if (cur && cur.docId) Compat.applyLocal('etmf_remark_'+cur.docId, r.current);
        }
        throw new Error(r.message);
    }
    var d = r.data || {};
    if (d.meta) Object.assign(m, d.meta);
    if (d.docId && d.remark) Compat.applyLocal('etmf_remark_'+d.docId, d.remark);
    return true;
};

/* ---------------- 目录扫描：每层一个请求 ----------------
 * v1.27 扫目录树 / 仪表盘时每个目录发一个请求（一个项目几百个）。这里改为：第一次读到某一层
 * （项目层文件夹或某个中心文件夹）里的目录时，向服务端一次要整层的列表，放进扫描缓存；
 * 整层接口没有返回的目录，再按原来的方式单独读。 */
var origScanList = Scan.list.bind(Scan);
var treeLoads = {};
function layerBase(path){
    var root = String(S.cfg.rootPath || '').replace(/\/+$/,'');
    var p = String(path || '').replace(/\/+$/,'');
    if (!root || p.indexOf(root + '/') !== 0) return null;
    var segs = p.slice(root.length + 1).split('/');
    if (segs.length >= 2 && segs[1] === TRIAL_FOLDER) return root + '/' + segs[0] + '/' + TRIAL_FOLDER;
    if (segs.length >= 3 && segs[1] === SITE_FOLDER) return root + '/' + segs.slice(0, 3).join('/');
    return null;
}
function loadTree(base, gen){
    var key = base + '\u0000' + gen;
    if (!treeLoads[key]){
        treeLoads[key] = call('GET', '/api/fs/tree?' + qs({path:base})).then(function(r){
            if (!r.ok || !r.data || !r.data.dirs) return false;
            Object.keys(r.data.dirs).forEach(function(p){
                var arr = (r.data.dirs[p] || []).map(function(x){ return fixItem(x, p); });
                Scan.cache.set(p, {all:arr, dirs:arr.filter(function(x){ return x.type === 2; }),
                                   files:arr.filter(function(x){ return x.type !== 2; }), gen:gen});
            });
            return true;
        }, function(){ return false; });
        // 只保留最近的几次，避免内存一直涨
        var keys = Object.keys(treeLoads);
        if (keys.length > 50) keys.slice(0, keys.length - 50).forEach(function(k){ delete treeLoads[k]; });
    }
    return treeLoads[key];
}
Scan.list = async function(path, force){
    var base = layerBase(path);
    if (!base) return origScanList(path, force);
    var hit = this.cache.get(path);
    if (!force && hit) return hit;
    if (force && hit && hit.gen === this.gen) return hit;
    var gen = this.gen;
    await loadTree(base, gen);
    hit = this.cache.get(path);
    if (hit && hit.gen === gen) return hit;
    return origScanList(path, force);
};

/* ---------------- 目录树状态圆点 ----------------
 * v1.27 的问题：收到别人审批的通知时，只改了目录的汇总计数（status），没改这个目录“直属文件”的计数
 * （statusDirect）；随后刷新文件列表时按旧的直属计数再算一次差值，同一次驳回被加了两遍（1 个文件显示 2）。
 * 这里和“自己审批”（bumpScanStatusByPath）一样，同时修正这两个计数。 */
window.shiftScanStatus = function(dirPath, fromStatus, toStatus){
    if (!dirPath) return false;
    var norm = function(x){ return String(x||'').replace(/\\/g,'/').replace(/\/+$/,''); };
    var dir = norm(dirPath);
    var from = fromStatus ? normStatusKey(fromStatus) : null;
    var to = toStatus ? normStatusKey(toStatus) : null;
    if (from && to && from === to) return false;
    var changed = false;
    Object.keys(S.scanMap || {}).forEach(function(k){
        var sc = S.scanMap[k]; if (!sc || !sc.stats) return;
        var touched = false;
        Object.keys(sc.stats).forEach(function(p){
            var np = norm(p);
            if (dir !== np && dir.indexOf(np + '/') !== 0) return;
            var node = sc.stats[p]; if (!node || !node.status) return;
            var targets = [node.status];
            if (np === dir && node.statusDirect) targets.push(node.statusDirect);
            targets.forEach(function(t){
                if (from && t[from] > 0) t[from]--;
                if (to) t[to] = (t[to] || 0) + 1;
            });
            touched = true;
        });
        if (touched){ changed = true; Scan.save(k, sc); }
    });
    if (changed) refreshScanDots();
    return changed;
};

/* 目录树重画（例如扫描完成时）会把用户已展开的分类全部收起，这里重画后恢复展开状态和当前选中项 */
var origRenderTree = window.renderTree;
window.renderTree = function(){
    var tc = document.getElementById('treeContainer');
    var open = [];
    var label = function(it){ var l = it && it.querySelector('.tree-label'); return l ? l.textContent.trim() : ''; };
    if (tc) tc.querySelectorAll('.tree-children.expanded').forEach(function(ch){
        var k = label(ch.previousElementSibling); if (k) open.push(k);
    });
    var r = origRenderTree.apply(this, arguments);
    tc = document.getElementById('treeContainer');
    if (tc){
        if (open.length) tc.querySelectorAll('.tree-children').forEach(function(ch){
            var it = ch.previousElementSibling;
            if (open.indexOf(label(it)) >= 0 && !ch.classList.contains('expanded')){
                ch.classList.add('expanded');
                var tg = it.querySelector('.tree-toggle'); if (tg) tg.textContent = '\u25BC';
            }
        });
        if (S.currentCat2) tc.querySelectorAll('.tree-item[data-cat2]').forEach(function(it){
            var on = it.getAttribute('data-cat1') === S.currentCat1 && it.getAttribute('data-cat2') === S.currentCat2 &&
                     (it.getAttribute('data-cat3') || null) === (S.currentCat3 || null);
            if (on) it.classList.add('active');
        });
    }
    return r;
};

/* ---------------- 启动 ---------------- */
async function start(){
    await window.__etmfInit();
    var me = await call('GET', '/api/auth/me', null, {noReauth:true});
    if (!me.ok){                                          // 未登录：清掉上一个人留下的本机数据，停在登录页
        Compat.clearShared();
        return;
    }
    await Compat.afterAuth(me.data);
    hideLoginPage();
    updateConnDisp();
    setHeaderUser();
    applySystemVisibility();
    afterLogin().catch(function(e){ console.warn('登录后加载失败', e); });
}
start().catch(function(e){ console.error('页面初始化失败', e); });
})();
