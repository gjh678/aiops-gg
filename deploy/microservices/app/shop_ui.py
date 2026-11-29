#!/usr/bin/env python3
"""店面 UI：单文件、零外部依赖。商品 / 购物车 / 付款页 / 支付结果 / 我的订单。"""
from __future__ import annotations

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>杉杉小店 · 购物演示</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--line:#e5e8ee;--text:#1c2330;--muted:#7a8494;
--primary:#2563eb;--primary-d:#1d4ed8;--ok:#0f9d58;--bad:#d93025;--warn:#e8890c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
header{background:#fff;border-bottom:1px solid var(--line);padding:12px 20px;display:flex;
align-items:center;gap:18px;position:sticky;top:0;z-index:2}
h1{font-size:17px;margin:0;font-weight:650}nav{display:flex;gap:6px;margin-left:auto}
.tab{border:1px solid transparent;background:transparent;color:var(--muted);padding:7px 13px;
border-radius:8px;cursor:pointer;font-size:13px;transition:.15s}
.tab:hover{background:#eef2ff;color:var(--primary)}.tab.on{background:var(--primary);color:#fff}
.badge{background:var(--primary);color:#fff;border-radius:10px;padding:0 6px;font-size:11px;margin-left:4px}
main{max-width:960px;margin:22px auto;padding:0 16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;
transition:.15s}.card:hover{box-shadow:0 6px 18px rgba(30,50,90,.08);transform:translateY(-1px)}
.name{font-weight:600;font-size:15px}.desc{color:var(--muted);font-size:12px;min-height:34px}
.price{color:var(--bad);font-size:18px;font-weight:700;margin:8px 0}
.stock{color:var(--muted);font-size:12px}
.btn{border:1px solid var(--primary);background:var(--primary);color:#fff;padding:8px 14px;
border-radius:8px;cursor:pointer;font-size:13px;transition:.15s}
.btn:hover{background:var(--primary-d);border-color:var(--primary-d);transform:translateY(-1px)}
.btn:active{transform:scale(.97)}.btn.ghost{background:#fff;color:var(--primary)}
.btn.ghost:hover{background:#eef2ff}.btn:disabled{opacity:.5;cursor:not-allowed;transform:none}
.row{display:flex;align-items:center;gap:10px}.right{margin-left:auto}
.line{border-top:1px solid var(--line);margin:14px 0}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin-bottom:14px}
.qty{width:58px;padding:5px 8px;border:1px solid var(--line);border-radius:6px;text-align:center}
.msg{padding:10px 14px;border-radius:8px;margin:10px 0;font-size:13px}
.msg.ok{background:#e8f5e9;color:var(--ok)}.msg.bad{background:#fdecea;color:var(--bad)}
.msg.info{background:#eef2ff;color:var(--primary)}
.muted{color:var(--muted);font-size:12px}.empty{text-align:center;color:var(--muted);padding:38px 0}
.total{font-size:20px;font-weight:700;color:var(--bad)}
.pay-methods{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:12px 0}
.pay-method{border:1px solid var(--line);border-radius:10px;padding:12px;cursor:pointer;
background:#fff;text-align:left;transition:.15s}
.pay-method:hover{border-color:var(--primary);background:#f5f8ff}
.pay-method.on{border-color:var(--primary);background:#eef2ff;box-shadow:0 0 0 1px var(--primary) inset}
.pay-method b{display:block;font-size:14px}.pay-method span{color:var(--muted);font-size:12px}
.order{border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:10px}
.order-head{display:flex;align-items:center;gap:12px;cursor:pointer}
.order-head:hover{background:#fafbff}
.tag{display:inline-block;border-radius:6px;padding:1px 8px;font-size:12px;background:#eef2ff;color:var(--primary)}
.tag.ok{background:#e8f5e9;color:var(--ok)}.tag.bad{background:#fdecea;color:var(--bad)}
.tag.warn{background:#fff4e5;color:var(--warn)}
.pay-row{display:flex;gap:10px;padding:6px 0;border-bottom:1px dashed var(--line);font-size:12px;color:var(--muted)}
#toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#1c2330;color:#fff;
padding:10px 18px;border-radius:8px;font-size:13px;opacity:0;pointer-events:none;transition:.2s}
#toast.show{opacity:1}
</style>
</head>
<body>
<header>
  <h1>杉杉小店</h1>
  <span class="muted">访客模式 · 模拟支付</span>
  <nav>
    <button class="tab on" data-view="products">商品</button>
    <button class="tab" data-view="cart">购物车<span class="badge" id="cartCount">0</span></button>
    <button class="tab" data-view="orders">我的订单</button>
  </nav>
</header>
<main>
  <div id="msg"></div>
  <section id="view-products"><div class="grid" id="productList"></div></section>
  <section id="view-cart" hidden><div class="panel" id="cartPanel"></div></section>
  <section id="view-pay" hidden><div class="panel" id="payPanel"></div></section>
  <section id="view-result" hidden><div class="panel" id="resultPanel"></div></section>
  <section id="view-orders" hidden><div class="panel" id="ordersPanel"></div></section>
  <section id="view-detail" hidden><div class="panel" id="detailPanel"></div></section>
</main>
<div id="toast"></div>
<script>
var CART={}, CURRENT=null, PENDING=null, PAY_METHOD='balance';
var METHOD_CN={balance:'余额支付',card:'银行卡',cod:'货到付款'};
var STATUS_CN={pending_payment:'待支付',paid:'已支付',payment_failed:'支付失败',cancelled:'已取消'};
var PAY_CN={pending:'待支付',paid:'已支付',success:'成功',timeout:'支付超时',declined:'支付被拒绝',cancelled:'已取消'};
function $(id){return document.getElementById(id)}
function money(c){return '¥'+(Number(c)/100).toFixed(2)}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function statusTag(s){var cls=s==='paid'?'ok':(s==='payment_failed'?'bad':(s==='pending_payment'?'warn':''));
  return '<span class="tag '+cls+'">'+esc(STATUS_CN[s]||s||'-')+'</span>'}
function payTag(s){var cls=s==='success'||s==='paid'?'ok':(s==='timeout'||s==='declined'?'bad':'');
  return '<span class="tag '+cls+'">'+esc(PAY_CN[s]||s||'-')+'</span>'}
function toast(t){var e=$('toast');e.textContent=t;e.classList.add('show');
  clearTimeout(e._t);e._t=setTimeout(function(){e.classList.remove('show')},1800)}
function say(text,kind){$('msg').innerHTML='<div class="msg '+kind+'">'+text+'</div>';
  setTimeout(function(){var m=$('msg').firstChild;if(m)m.remove()},6000)}
function show(v){['products','cart','pay','result','orders','detail'].forEach(function(x){
  $('view-'+x).hidden=(x!==v)});
  document.querySelectorAll('.tab').forEach(function(b){
    b.classList.toggle('on',b.dataset.view===v||(v==='pay'||v==='result'||v==='detail')&&b.dataset.view==='cart')})}
async function api(path,opt){opt=opt||{};opt.headers=opt.headers||{};
  if(opt.body)opt.headers['Content-Type']='application/json';
  try{var r=await fetch(path,opt);var d=await r.json();return {code:r.status,data:d}}
  catch(e){return {code:0,data:{error:'网络异常，请稍后重试'}}}}

async function loadProducts(){
  var r=await api('/api/products');
  if(r.code!==200){say(r.data.error||'商品列表加载失败','bad');return}
  var list=r.data.products||[];
  $('productList').innerHTML=list.length?list.map(function(p){
    return '<div class="card"><div class="name">'+esc(p.name)+'</div>'+
      '<div class="desc">'+esc(p.description)+'</div>'+
      '<div class="price">'+money(p.price_cents)+'</div>'+
      '<div class="stock">库存 '+p.stock+' 件</div>'+
      '<div class="row" style="margin-top:12px">'+
      '<button class="btn ghost" data-detail="'+esc(p.sku)+'">详情</button>'+
      '<button class="btn right" data-add="'+esc(p.sku)+'">加入购物车</button></div></div>'
  }).join(''):'<div class="empty">暂无在售商品</div>';
  $('productList').querySelectorAll('[data-add]').forEach(function(b){
    b.onclick=function(){add(b.dataset.add,1)}});
  $('productList').querySelectorAll('[data-detail]').forEach(function(b){
    b.onclick=function(){detail(b.dataset.detail)}});
}
async function detail(sku){
  var r=await api('/api/products/'+encodeURIComponent(sku));
  if(r.code!==200){say('商品信息加载失败','bad');return}
  var p=r.data.product;CURRENT=p;
  $('detailPanel').innerHTML='<div class="row"><div class="name">'+esc(p.name)+'</div>'+
    '<button class="btn ghost right" id="backBtn">返回列表</button></div>'+
    '<div class="line"></div><div class="desc" style="font-size:13px">'+esc(p.description)+'</div>'+
    '<div class="price">'+money(p.price_cents)+'</div><div class="stock">库存 '+p.stock+' 件 · '+esc(p.sku)+'</div>'+
    '<div class="row" style="margin-top:16px"><span>数量</span>'+
    '<input class="qty" id="detailQty" type="number" min="1" max="'+p.stock+'" value="1">'+
    '<button class="btn" id="detailAdd">加入购物车</button></div>';
  $('backBtn').onclick=function(){show('products')};
  $('detailAdd').onclick=function(){add(p.sku,Number($('detailQty').value)||1)};
  show('detail');
}
async function add(sku,qty){
  var r=await api('/api/cart/items',{method:'POST',body:JSON.stringify({sku:sku,quantity:qty})});
  if(r.code!==200){say(r.data.error||'加入购物车失败','bad');return}
  CART=r.data.items;count();toast('已加入购物车');say('已加入购物车','ok');
}
function count(){var n=0;for(var k in CART)n+=Number(CART[k]||0);$('cartCount').textContent=n}
async function loadCart(){
  var r=await api('/api/cart');
  if(r.code!==200){say('购物车加载失败','bad');return}
  CART=r.data.items||{};count();
  var skus=Object.keys(CART);
  if(!skus.length){$('cartPanel').innerHTML='<div class="empty">购物车还是空的</div>';return}
  var p=await api('/api/products');var map={};(p.data.products||[]).forEach(function(x){map[x.sku]=x});
  var total=0,rows=skus.map(function(sku){
    var item=map[sku]||{name:sku,price_cents:0};var sub=item.price_cents*CART[sku];total+=sub;
    return '<div class="row" style="padding:10px 0;border-bottom:1px solid var(--line)">'+
      '<div style="min-width:150px"><b>'+esc(item.name)+'</b><div class="muted">'+esc(sku)+'</div></div>'+
      '<input class="qty" type="number" min="1" value="'+CART[sku]+'" data-qty="'+esc(sku)+'">'+
      '<span>'+money(sub)+'</span><button class="btn ghost right" data-del="'+esc(sku)+'">删除</button></div>'
  }).join('');
  $('cartPanel').innerHTML='<div class="name">购物车</div><div class="line"></div>'+rows+
    '<div class="row" style="margin-top:16px"><span class="total">合计 '+money(total)+'</span>'+
    '<button class="btn right" id="checkoutBtn">去结算</button></div>';
  $('cartPanel').querySelectorAll('[data-qty]').forEach(function(i){
    i.onchange=async function(){var r=await api('/api/cart/items/'+encodeURIComponent(i.dataset.qty),
      {method:'PATCH',body:JSON.stringify({quantity:Number(i.value)})});
      if(r.code===200){CART=r.data.items;count();loadCart()}else toast('修改失败')}});
  $('cartPanel').querySelectorAll('[data-del]').forEach(function(b){
    b.onclick=async function(){var r=await api('/api/cart/items/'+encodeURIComponent(b.dataset.del),{method:'DELETE'});
      if(r.code===200){CART=r.data.items;count();loadCart()}}});
  $('checkoutBtn').onclick=startCheckout;
}

async function startCheckout(){
  var btn=$('checkoutBtn');if(btn){btn.disabled=true;btn.textContent='正在生成订单…'}
  var key='ui-'+Date.now()+'-'+Math.random().toString(36).slice(2,8);
  var r=await api('/api/orders/draft',{method:'POST',headers:{'Idempotency-Key':key},body:'{}'});
  if(btn){btn.disabled=false;btn.textContent='去结算'}
  if(r.code!==200||!r.data.order){say(r.data.error||'生成订单失败','bad');return}
  PENDING=r.data.order;PAY_METHOD='balance';renderPay();show('pay');
}
function renderPay(){
  var o=PENDING||{};var rows=(o.items||[]).map(function(it){
    return '<div class="row" style="padding:6px 0"><span>'+esc(it.name)+' × '+it.quantity+
      '</span><span class="right">'+money(it.price_cents*it.quantity)+'</span></div>'}).join('');
  $('payPanel').innerHTML='<div class="row"><div class="name">确认订单并付款</div>'+
    '<span class="muted right">订单号 '+esc(o.order_id)+'</span></div>'+
    '<div class="line"></div>'+rows+
    '<div class="row" style="margin-top:10px"><span class="total">应付 '+money(o.total_cents)+'</span></div>'+
    '<div class="line"></div><div class="name" style="font-size:14px">选择支付方式</div>'+
    '<div class="pay-methods">'+
    ['balance','card','cod'].map(function(m){
      return '<button type="button" class="pay-method'+(m===PAY_METHOD?' on':'')+'" data-method="'+m+'">'+
        '<b>'+METHOD_CN[m]+'</b><span>'+(m==='cod'?'收货时付款':'模拟扣款')+'</span></button>'}).join('')+
    '</div><div class="muted">演示环境：不会真实扣款，支付结果由模拟支付返回。</div>'+
    '<div class="row" style="margin-top:16px"><button class="btn ghost" id="cancelPay">取消订单</button>'+
    '<button class="btn right" id="confirmPay">确认支付 '+money(o.total_cents)+'</button></div>';
  $('payPanel').querySelectorAll('[data-method]').forEach(function(b){
    b.onclick=function(){PAY_METHOD=b.dataset.method;
      $('payPanel').querySelectorAll('[data-method]').forEach(function(x){x.classList.toggle('on',x===b)})}});
  $('cancelPay').onclick=cancelDraft;
  $('confirmPay').onclick=confirmPay;
}
async function confirmPay(){
  if(!PENDING)return;
  var btn=$('confirmPay');btn.disabled=true;btn.textContent='支付处理中…';
  var r=await api('/api/orders/'+encodeURIComponent(PENDING.order_id)+'/pay',
    {method:'POST',body:JSON.stringify({method:PAY_METHOD})});
  btn.disabled=false;btn.textContent='确认支付';
  if(r.code===0){say('网络异常，请重试','bad');return}
  renderResult(r.data,r.code);show('result');
  CART={};count();loadProducts();
}
async function cancelDraft(){
  if(!PENDING)return;
  var r=await api('/api/orders/'+encodeURIComponent(PENDING.order_id)+'/cancel',{method:'POST',body:'{}'});
  if(r.code===200){toast('订单已取消');PENDING=null;loadCart();show('cart')}
  else{say(r.data.error||'取消失败','bad')}
}
function renderResult(d,code){
  var o=d.order||{};var ok=code===200&&d.status==='ok';
  $('resultPanel').innerHTML='<div class="msg '+(ok?'ok':'bad')+'">'+
    (ok?'支付成功，订单已生效':'支付未完成：'+esc(d.error||'请稍后重试'))+'</div>'+
    '<div class="line"></div>'+
    '<div class="row"><span class="muted">订单号</span><b class="right">'+esc(o.order_id||'-')+'</b></div>'+
    '<div class="row"><span class="muted">金额</span><b class="right">'+money(o.total_cents||0)+'</b></div>'+
    '<div class="row"><span class="muted">订单状态</span><span class="right">'+statusTag(o.status)+'</span></div>'+
    '<div class="row"><span class="muted">支付状态</span><span class="right">'+payTag(o.payment_status)+'</span></div>'+
    '<div class="row"><span class="muted">支付方式</span><span class="right">'+esc(METHOD_CN[o.payment_method]||'-')+'</span></div>'+
    '<div class="row" style="margin-top:16px"><button class="btn ghost" id="backShop">继续购物</button>'+
    '<button class="btn right" id="viewOrders">查看我的订单</button></div>';
  $('backShop').onclick=function(){show('products');loadProducts()};
  $('viewOrders').onclick=function(){show('orders');loadOrders()};
}

async function loadOrders(){
  var r=await api('/api/orders');
  if(r.code!==200){say('订单加载失败','bad');return}
  var list=r.data.orders||[];
  if(!list.length){$('ordersPanel').innerHTML='<div class="empty">还没有订单</div>';return}
  $('ordersPanel').innerHTML='<div class="row"><div class="name">我的订单</div>'+
    '<span class="muted right">共 '+list.length+' 笔 · 仅当前访客可见</span></div><div class="line"></div>'+
    list.map(function(o){
      var pays=(o.payments||[]).map(function(p){
        return '<div class="pay-row"><span>'+esc(p.created_at)+'</span><span>'+esc(METHOD_CN[p.method]||p.method)+
          '</span><span class="right">'+money(p.amount_cents)+'</span>'+payTag(p.status)+
          '<span class="muted">'+esc(p.payment_id)+'</span></div>'}).join('');
      var items=(o.items||[]).map(function(it){
        return '<div class="row" style="padding:2px 0;font-size:13px"><span>'+esc(it.name)+' × '+it.quantity+
          '</span><span class="right">'+money(it.price_cents*it.quantity)+'</span></div>'}).join('');
      return '<div class="order"><div class="order-head" data-order="'+esc(o.order_id)+'">'+
        '<b>'+esc(o.order_id)+'</b>'+statusTag(o.status)+payTag(o.payment_status)+
        '<span class="muted">'+esc(o.created_at)+'</span>'+
        '<span class="right">'+money(o.total_cents)+'</span></div>'+
        '<div class="order-detail" hidden><div class="line"></div>'+items+
        '<div class="line"></div><div class="muted">付款记录</div>'+
        (pays||'<div class="pay-row">暂无付款记录</div>')+'</div></div>'}).join('');
  $('ordersPanel').querySelectorAll('[data-order]').forEach(function(h){
    h.onclick=function(){var d=h.parentNode.querySelector('.order-detail');d.hidden=!d.hidden}});
}

document.querySelectorAll('.tab').forEach(function(b){b.onclick=function(){
  show(b.dataset.view);
  if(b.dataset.view==='products')loadProducts();
  if(b.dataset.view==='cart')loadCart();
  if(b.dataset.view==='orders')loadOrders()}});
api('/api/cart').then(function(r){if(r.code===200){CART=r.data.items||{};count()}});
loadProducts();
</script>
</body>
</html>
"""


def page() -> str:
    return PAGE
