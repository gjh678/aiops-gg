
/* 主题初始化必须早于渲染，否则会先闪一下默认色再变 */
(function(){
  var urlTheme = new URLSearchParams(location.search).get('theme');
  var saved = localStorage.getItem('aiops-theme');
  var prefers = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.setAttribute('data-theme', urlTheme || saved || (prefers ? 'dark' : 'light'));
})();
</script>
</head>
<body data-page-node-id="rCrvZIDRGavXOXewjAmsEH">

<header class="header" data-page-node-id="KxtNlNXhZm1ouTYcmvOjmi">
  <button class="btn btn--icon" id="menuBtn" type="button" aria-label="打开导航" aria-expanded="false" aria-controls="sider" style="display:none" data-page-node-id="6LUPzXQ6821zQu1KBLCN4L">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="ns4Q8J6WaFAYUK2MvxThx0"><path d="M3 6h18M3 12h18M3 18h18" data-page-node-id="A0OFu79WoHDNrJ1vhVCTme"/></svg>
  </button>
  <div class="logo" data-page-node-id="92utTLVHsHI3HmRGrtdExG">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="qhhVHde486SIu7mvgGsnbf"><path d="M3 13h4l3 8 4-16 3 8h4" data-page-node-id="MFqj46TIuCG1bqv6LoxuCq"/></svg>
    AIOps 控制台
  </div>
  <span class="env" id="envTag" data-page-node-id="EErLT4JG8YltWzEF4s9tCO">环境 读取中</span>
  <span class="spacer" data-page-node-id="cQ7r4HfMxK1bQCv0WSV2y9"></span>
  <div class="meta" data-page-node-id="aeGOD4AJauBuvNsfQWPIc0">
    <span data-page-node-id="nJkGg2IkBG66IaiyY0eqxS">版本 <b id="version" data-page-node-id="TcM9u8MKRqFFCQ4HC6GMM9">读取中</b></span>
    <span data-page-node-id="XwdGl00VaNQCjDcYDef1Lz">已运行 <b id="uptime" data-page-node-id="6Qm7GpJzWiA7GG5iK9QALv">读取中</b></span>
    <span data-page-node-id="hayhUfochKXSAmq9homENV">模型 <b id="llm" data-page-node-id="HMz9haUXcsBp9eIpvDQ4Sr">读取中</b></span>
    <span id="ts" data-page-node-id="E6ASlsOH40MeqU6oVOhGoc">读取中</span>
  </div>
  <input class="input input--sm" id="token" type="password" autocomplete="off" placeholder="X-Access-Token" style="display:none;width:240px" aria-label="访问令牌" data-page-node-id="lVHWueOXFYR3ISLlhuUIqv">
  <button class="btn" id="tokenSave" type="button" style="display:none" data-page-node-id="D8OX9Tc8HmJCK5BU1t86iN">保存</button>
  <button class="theme-btn" id="themeBtn" type="button" aria-label="切换深浅色" title="切换深浅色"
    onclick="var d=document.documentElement,t=d.getAttribute('data-theme')==='dark'?'light':'dark';d.setAttribute('data-theme',t);localStorage.setItem('aiops-theme',t)">
    <svg class="ic-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
    <svg class="ic-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
  </button>
  <button class="btn btn--primary" id="refresh" type="button" data-page-node-id="ehjLrkMRN1P8Oqgeec8AA5">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="rRcZ0eUAntxCNVMLHDR5h3"><path d="M21 12a9 9 0 1 1-3-6.7M21 4v5h-5" data-page-node-id="UkjqsADZFQXdvi9qu68Ckr"/></svg>
    刷新
  </button>
</header>

<div class="body" data-page-node-id="AyOiPUlVCDMJvdL0zj3wm6">
  <aside class="sider" id="sider" data-page-node-id="LbtZxGJXOkekLABrvPKM9S">
    <nav aria-label="主导航" data-page-node-id="Okrt8ONibNGXFmRO2V8GVF">
      <ul class="menu" data-page-node-id="HLCZyFGc5lwzE7YzQ4Sts6">
        <li data-page-node-id="wAqkxkSXMmpqfuVxCbS5Co"><a data-view="desk" data-page-node-id="NH9h3ZbXvRyGmGMUCNuKP3">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="9zzHGd8kKU2Incvqb4ljGj"><rect x="3" y="3" width="7" height="7" rx="1" data-page-node-id="N15H63RnH9PfMKAoyudyll"/><rect x="14" y="3" width="7" height="7" rx="1" data-page-node-id="ABX881adD1BotWzK6S759N"/><rect x="3" y="14" width="7" height="7" rx="1" data-page-node-id="U1Tuzp2NJ8ZWwGUWAMFYdc"/><rect x="14" y="14" width="7" height="7" rx="1" data-page-node-id="FF5MCcePRHazO6BhAQOVSf"/></svg>
          状态总览</a></li>
        <li data-page-node-id="xrOxAULLnQjkQGPVrex6Dl"><a data-view="alerts" data-page-node-id="ZBtSEYg9jDzzFJpxiGAL9k">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="MCQGeQrrUuX0rDgQfqavds"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" data-page-node-id="ai5XQHSkeifjHPxnd3FORg"/><path d="M13.7 21a2 2 0 0 1-3.4 0" data-page-node-id="4WXx0Ems3gdKKaha2Zf1H8"/></svg>
          告警中心<span class="badge" id="navAlerts" data-zero="1" data-page-node-id="BcbcleXpAdptRMEnO5Bszu">0</span></a></li>
        <li data-page-node-id="GnjRJhivTW1TBZTNvdyO5l"><a data-view="multi" data-page-node-id="F55FkTbjejdfMBfHZnOLPR">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="nr62cWpIPQzHrOVn2sGj5v"><circle cx="9" cy="8" r="3" data-page-node-id="G0ZH5nQEvE6ZoAFAjJBUyZ"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6" data-page-node-id="tzxdfSs4DGf9tItD2Swvgr"/><circle cx="17" cy="9" r="2.4" data-page-node-id="S48LlO4HBxUKbApb9syuDU"/><path d="M15.5 20c0-2.5 1.6-4.5 3.5-4.5s3.5 2 3.5 4.5" data-page-node-id="9i5SyWt9YS5pqqfqBtUkit"/></svg>
          多岗协同<span class="badge" id="navCases" data-zero="1" data-page-node-id="ZpOnvK29WgCExNrXEWN9aN">0</span></a></li>
        <li data-page-node-id="6Se8D4eZeFgxaYf5GVBKII"><a data-view="single" data-page-node-id="HlqQMEQL57mB0IlaWrn9nL">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="8HCffkwDN8Shhlt2sP8Bj8"><rect x="2" y="4" width="20" height="16" rx="2" data-page-node-id="Na9Y8KrE52G50tZA8SH36F"/><path d="M6 9l3 3-3 3M12 15h6" data-page-node-id="RkCBPOwBRjEe2DHpRD6v9F"/></svg>
          单岗控制台</a></li>
        <li data-page-node-id="bg5YabHzzqQT3xbCi7tYfW"><a data-view="trace" data-page-node-id="rtsJg5VASdAvAaVpaTndna">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="CgtnToPUgLr6Qq6EQyUgF0"><path d="M4 6h6l2 3h8M4 12h10M4 18h7" data-page-node-id="hH1KPBbAJJrxLemhDpJLgN"/></svg>
          轨迹回放</a></li>
        <li data-page-node-id="aNo2mTxRASAOS5lDRjoST2"><a data-view="actions" data-page-node-id="kEeQJo20OZm0aOk9oxkG6k">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="VtSAHt1J7xzWwpAf0lAvqD"><path d="M12 2 4 6v6c0 5 3.5 8.5 8 10 4.5-1.5 8-5 8-10V6z" data-page-node-id="V3yPjTdiFQbTAvNkGxAI9O"/><path d="M9 12l2 2 4-4" data-page-node-id="gKNiN9CmKGwncajEr9Y2HB"/></svg>
          动作白名单</a></li>
        <li data-page-node-id="Gn6xiXEhEG2hNCiXmu1sVl"><a href="/docs" target="_blank" rel="noreferrer" data-page-node-id="ELhYZgCMIk31QBSZixdhIv">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="1KZBso0r65DArSMRWkE6yc"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" data-page-node-id="P2IF3JZajqP5xS83qNp4Kf"/><path d="M14 2v6h6" data-page-node-id="rCiLGQE31NVgAbQEFbvI4L"/></svg>
          API 文档<span class="ext" data-page-node-id="MukQhbW33DYmVq0rd2B6GM">新窗口</span></a></li>
      </ul>
    </nav>
    <div class="sider-foot" data-page-node-id="b60HpEXT30Uh5p8JH4i6WW">
      <div class="row" data-page-node-id="tnaFxxILqc8AOeF7QGfBIP"><span data-page-node-id="fOTU6it73BP14CBKqqpthd">Prometheus</span><span id="srcProm" data-page-node-id="3A8kEF5TFeEdNjKJSTpPf3">读取中</span></div>
      <div class="row" data-page-node-id="z8uMqMwKM4hwgJEiEDxd3U"><span data-page-node-id="SPEFepWArrBKB10XMoVl0Q">工单目录</span><span class="mono" id="srcTickets" data-page-node-id="hfKQ86cp6jvumBLex5CpxC">读取中</span></div>
    </div>
  </aside>

  <main class="content" data-page-node-id="zxn6EWO5DiNOxQM4kpDeT8">
    <!-- 值班台 -->
    <section class="view" id="view-desk" data-page-node-id="1jDAp5qBtbnAD09AiYN7mu">
      <section class="card" aria-label="状态总览" data-page-node-id="PzBUGx6Tu7rW97P7EMTkkU">
        <div class="card-head" data-page-node-id="DzcOwyTJ6DUyUDcd5XHfOF">
          <h2 data-page-node-id="03L925H5yBjwuLYzOuPzsF">状态总览</h2>
          <div class="extra" id="ovMeta" data-page-node-id="zljyjG0mqcBYniurVI8spr">读取中</div>
        </div>
        <div class="card-body" id="overviewRegion" aria-live="polite" data-page-node-id="BlCbvfBamSlps44PLycV4e">
          <div class="skel skel--w3" style="margin:0 0 8px" data-page-node-id="68mf6aPmLutZFtovcDGyjU"></div><div class="skel skel--w2" style="margin:0" data-page-node-id="oUdr8vsiZ8cdt6cLaGKoyF"></div>
        </div>
      </section>
      <div class="stats" aria-label="值班指标" data-page-node-id="oQXEVQ7sYVBuZvisnIA2Ju">
        <div class="stat" data-tone="alert" data-page-node-id="6bpMydVyuFqMWPl4W2oAWh"><div class="label" data-page-node-id="PB3MRQVOnNqhkrxU9jZp6y">未恢复告警</div><div class="value" id="sAlerts" data-page-node-id="pyE3iHH6b1iy6C3PCpmLdP">0</div><div class="sub" id="sAlertsSub" data-page-node-id="XAjmZPDk9UPkdod8nQS1zD">读取中</div></div>
        <div class="stat" data-tone="pending" data-page-node-id="dBVGMqFIOIQLOG8VZiAQ9B"><div class="label" data-page-node-id="1ahWBeTcq8buN4rymPy82c">待审批工单</div><div class="value" id="sPending" data-page-node-id="yvhcE3FD1ziirFU991MLER">0</div><div class="sub" id="sPendingSub" data-page-node-id="J7HhD3jb1UfhVvc8WT5EBQ">读取中</div></div>
        <div class="stat" data-tone="ok" data-page-node-id="gF4ZEMUaUEeJd3tFbxFz9F"><div class="label" data-page-node-id="jLdAfdx3jLdcW9kYnDQuly">已关单工单</div><div class="value" id="sClosed" data-page-node-id="9z6gbzyHLzAuWiG8iUTTRs">0</div><div class="sub" id="sClosedSub" data-page-node-id="F3PCSA8eeXwdMyyMv1fwqV">读取中</div></div>
        <div class="stat" data-page-node-id="WrrP2Ng0RxMQfMYu8YKRHa"><div class="label" data-page-node-id="giYqaYp2bbaVdRjNlUC7gn">白名单动作</div><div class="value" id="sActions" data-page-node-id="wjBb7Y2BvVMLwOFZmq2IOD">0</div><div class="sub" id="sActionsSub" data-page-node-id="WCkvUNIZ5DInh9qxFoZBIr">读取中</div></div>
      </div>
      <div class="grid-2" data-page-node-id="hIK8b7CuxxjJEmBbypURPO">
        <section class="card" data-page-node-id="Rr7EZJpDCzZMbdECMTjv88">
          <div class="card-head" data-page-node-id="2qyKSrIsJrmrQWyoFQ5DWp"><h2 data-page-node-id="ngHfsteCaljfXWS2E3QHhy">告警流</h2><div class="extra" data-page-node-id="KlNC6EJDbYdTOex5AbnI79"><button class="btn btn--link btn--sm" type="button" data-goto="alerts" data-page-node-id="OvsHGciuATPUHrbwrEepPH">全部</button></div></div>
          <div class="card-body card-body--flush" id="deskAlerts" data-page-node-id="T0IrptUGnnwE2t4V99CHG5"></div>
        </section>
        <section class="card" data-page-node-id="YzGKVkrZtPLJRtVpPieiRZ">
          <div class="card-head" data-page-node-id="Y1vCtD4Nj6LNT5FFEUYcAw"><h2 data-page-node-id="uvqjG4sfldXatTWdE9ziTD">工单队列</h2><div class="extra" data-page-node-id="orv6TFDESlN9sXg4qZhGKT"><button class="btn btn--link btn--sm" type="button" data-goto="multi" data-page-node-id="aGG88dPscp7sI3CcHDv9y6">全部</button></div></div>
          <div class="card-body card-body--flush" id="deskCases" data-page-node-id="4FNUUMa3moxP19o23GWR8z"></div>
        </section>
      </div>
    </section>

    <!-- 告警中心 -->
    <section class="view" id="view-alerts" hidden data-page-node-id="0aE5wOFgzNI8lAI2q9MTaC">
      <section class="card" data-page-node-id="CTSN7ncsfgQMdkgXBKOSGD">
        <div class="card-head" data-page-node-id="fms61Be2Rv3vTZBcCCp2R0">
          <h2 data-page-node-id="tkcDajwbb36s6ehKl4puJ1">告警中心</h2>
          <div class="extra" data-page-node-id="H0mbCtz88TmdiAj468XTJh">
            <div class="segmented" id="alertSeg" role="group" aria-label="按严重程度筛选告警" data-page-node-id="jqtpsSadpHqwLDRSyhcy12">
              <button type="button" data-f="all" aria-pressed="true" data-page-node-id="hiYMgPAb5pjH4bFB3Fb78i">全部</button>
              <button type="button" data-f="critical" aria-pressed="false" data-page-node-id="9AOu9ESHvdQUp3E5MpCAn7">严重</button>
              <button type="button" data-f="warning" aria-pressed="false" data-page-node-id="X45TRXfsJmFuLyAeKL0DML">警告</button>
              <button type="button" data-f="firing" aria-pressed="false" data-page-node-id="IdKRe8ZG1yFlF9XConMHuA">未恢复</button>
              <button type="button" data-f="resolved" aria-pressed="false" data-page-node-id="NxXHFdboC2gmZd7L5W7O1s">已恢复</button>
            </div>
            <button class="btn btn--sm" type="button" id="demoBtn" data-page-node-id="4GkyBTb3MQ3kFKuR9UHnXG">查看隔离演示</button>
          </div>
        </div>
        <div class="card-body card-body--flush" id="alertsRegion" data-page-node-id="F1uawauh31bUlY8HyZp6xZ"></div>
      </section>
    </section>

    <!-- 多岗协同 -->
    <section class="view" id="view-multi" hidden data-page-node-id="BOPUBLhNQRGUdGxcKy20DE">
      <section class="card" data-page-node-id="tbpPfQYJCHAoJ6Zp6tLIHq">
        <div class="card-head" data-page-node-id="Lc5gvhiZwQzO1Jra3jvAka"><h2 data-page-node-id="vSCxlX3WsYD1qVu85cIaAy">发起三岗诊断</h2><div class="extra" data-page-node-id="KS38f7GA67FeItUIjZLbuF">调度岗分诊 → 诊断岗取证 → 处置岗出方案，停在待人工审批</div></div>
        <div class="card-body" data-page-node-id="3vCatDCuSDyBKMvAO9WSct">
          <div class="field" style="min-width:100%" data-page-node-id="hZ0AJP45M1hA0gN7afF4jI">
            <label for="teamQuery" data-page-node-id="g50yEma0GqBWDKroDo347p">告警或现象描述</label>
            <textarea class="input" id="teamQuery" rows="3" placeholder="例如：/cart 接口 5 分钟错误率 100%，全部返回 500" style="height:auto;padding:8px 11px;resize:vertical"></textarea>
          </div>
          <div class="form-row" data-page-node-id="KGME2yuolEPpQlKYHfNkhj">
            <button class="btn btn--primary" type="button" id="teamRunBtn" data-page-node-id="pyddX6VCd7OGoEpdsFV9m5">发起三岗诊断</button>
            <span class="note" id="teamRunNote" data-page-node-id="SGt12gXQSGcDASmWj9WnTt">真实调用模型，约 30 到 90 秒</span>
          </div>
        </div>
      </section>
      <section class="role-grid" id="teamRoleCards" aria-label="三岗执行过程">
        <article class="role-card" data-role-card="review_dispatch"><div class="role-card-head"><span class="role-indicator" data-state="idle"></span><h3>调度岗</h3><span class="role-status">等待任务</span></div><div class="role-body note">接收告警并确定优先级和排查方向。</div></article>
        <article class="role-card" data-role-card="diagnosis"><div class="role-card-head"><span class="role-indicator" data-state="idle"></span><h3>诊断岗</h3><span class="role-status">等待交接</span></div><div class="role-body note">基于 Prometheus、主机与日志工具收集证据。</div></article>
        <article class="role-card" data-role-card="remediation"><div class="role-card-head"><span class="role-indicator" data-state="idle"></span><h3>处置岗</h3><span class="role-status">等待交接</span></div><div class="role-body note">根据诊断证据生成方案，等待人工审批。</div></article>
      </section>
      <section class="card" data-page-node-id="3Y2sio8lkRpETVbjJIcIQi">
        <div class="card-head" data-page-node-id="BCvqS4LmC8hIFimEDFp6i0">
          <h2 data-page-node-id="7sGYpzz51cTCteFXFoORtV">工单队列</h2>
          <div class="extra" data-page-node-id="3lwE9WaAE8OUuC0GCNB6MU">
            <div class="segmented" id="caseSeg" role="group" aria-label="按状态筛选工单" data-page-node-id="jO85SoEUNfYnOihQmv9WBu">
              <button type="button" data-f="all" aria-pressed="true" data-page-node-id="slJob1esNGIOQeWXd3gQyM">全部</button>
              <button type="button" data-f="awaiting_approval" aria-pressed="false" data-page-node-id="JhJBL9Ho0IY9GX1JXt9Pvb">待审批</button>
              <button type="button" data-f="closed" aria-pressed="false" data-page-node-id="WYW96n0CcBhGzzNVLOj4aM">已关单</button>
            </div>
          </div>
        </div>
        <div class="card-body card-body--flush" id="casesRegion" data-page-node-id="tdzypPAfmcmyWgLKPHS06I"></div>
      </section>
    </section>

    <!-- 单岗控制台 -->
    <section class="view" id="view-single" hidden data-page-node-id="e6VEEOEQQ8pypdxZtS7wug">
      <section class="card" data-page-node-id="rYPu0c8zBmJdU7uR8bHRaL">
        <div class="card-head" data-page-node-id="rdcFKbQDtEOq5x1duDzCi2"><h2 data-page-node-id="K5OjU9ZIBAVYYGjjyNJrqo">单岗诊断</h2><div class="extra" data-page-node-id="XgnmeqnkLScPNE1ntqAJUL">一个 ReAct 智能体自己想、自己调工具，用来对照多岗效果</div></div>
        <div class="card-body" data-page-node-id="xl5cI6nSPvrIGrjmIIj3kB">
          <div class="field" style="min-width:100%" data-page-node-id="khjB2G6EuR0YV3GiZ1d0CT">
            <label for="singleQuery" data-page-node-id="IpA89SGkIfkQgbDIiFeBol">问题描述</label>
            <textarea class="input" id="singleQuery" rows="3" placeholder="例如：catalogue 服务 P99 从 120ms 涨到 2s，同时出现 5xx" style="height:auto;padding:8px 11px;resize:vertical"></textarea>
          </div>
          <div class="form-row" data-page-node-id="JMiyG7Akbr98ZOdqiwwmYc">
            <div class="field" style="max-width:180px" data-page-node-id="dOz8U5QwQkCZAsEgS9nyc3">
              <label for="singleSteps" data-page-node-id="LwGVMuyb1pcmyr1xsTLHzt">最大步数</label>
              <input class="input" id="singleSteps" type="number" min="1" max="30" value="8" data-page-node-id="G7gIHlp3eXtGtF8cTNHMi7">
            </div>
            <button class="btn btn--primary" type="button" id="singleRunBtn" data-page-node-id="yCv8jevEGed72IcQR9h3K0">开始诊断</button>
            <span class="note" id="singleRunNote" data-page-node-id="CfVPlHlVNFMW2gBvN7uGTL">只读工具，不会执行任何写操作</span>
          </div>
        </div>
      </section>
      <section class="card" id="singleResultCard" hidden data-page-node-id="yP7hmvtb525hlQs2IsRgiX">
        <div class="card-head" data-page-node-id="W96CzZgFIDjlbVgRu0lnmi"><h2 data-page-node-id="oL0zG2CdJGgvp06LsbIt6l">诊断结果</h2><div class="extra" id="singleMeta" data-page-node-id="9rfreMYyiYnxEBHeWHe7YM"></div></div>
        <div class="card-body" id="singleResult" data-page-node-id="waiSc5NMy9GHGCneaDuxy4"></div>
      </section>
    </section>

    <!-- 轨迹回放 -->
    <section class="view" id="view-trace" hidden data-page-node-id="he8XTkuKz7JrnT6eQybKbH">
      <section class="card" data-page-node-id="C54jvwGcFTITGrrHUzGulm">
        <div class="card-head" data-page-node-id="yXZDzbyx8RAmZ8ZrjFEUto">
          <h2 data-page-node-id="Wkb7kYJNlePzaUEwhbHhST">轨迹回放</h2>
          <div class="extra" data-page-node-id="OHpk42CFCo5eDmGlgX7LTm">
            <button class="btn btn--sm" type="button" id="sampleTeam" data-page-node-id="QRrJSVlPYdHrFIbIWjtzOr">载入三岗示例</button>
            <button class="btn btn--sm" type="button" id="sampleSingle" data-page-node-id="gMulCsWRdsPoSYVhXn4PAq">载入单岗示例</button>
          </div>
        </div>
        <div class="card-body card-body--flush" id="traceRegion" data-page-node-id="VNEHFvh1WsCJp3k0x1O0i5"></div>
      </section>
    </section>

    <!-- 动作白名单 -->
    <section class="view" id="view-actions" hidden data-page-node-id="QqZeC4qt4pwO621QCPGyxO">
      <section class="card" data-page-node-id="qc59ln5YvIwUZwGkhujC86">
        <div class="card-head" data-page-node-id="UkQYiwdckIg61nOrOg6nzZ"><h2 data-page-node-id="M6ByAcDubSCkAipGmP9IOD">动作白名单</h2><div class="extra" data-page-node-id="wFD8ZaQovp9XARx8Peh5aK">审批时只能选这些动作，参数由服务端校验</div></div>
        <div class="card-body card-body--flush" id="actionsRegion" data-page-node-id="1CPem7nAkbqCHPHtLXLEAR"></div>
      </section>
    </section>
  </main>
</div>

<div class="mask" id="mask" data-page-node-id="iwQaSGfZ6rY9GQy0xSF1is"></div>
<aside class="drawer" id="drawer" role="dialog" aria-modal="true" aria-labelledby="drawerTitle" aria-hidden="true" data-page-node-id="tygx5BF1tsizVOCicaTb4X">
  <div class="drawer-head" data-page-node-id="e1C33fgzYvKIbAodPjJJm9">
    <h3 id="drawerTitle" data-page-node-id="F9yAjP8bKnbEY2YQou6J2T">详情</h3>
    <button class="btn btn--icon close" id="drawerClose" type="button" aria-label="关闭" data-page-node-id="VAt3wbtlJWqQwql2qiPvsQ">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" data-page-node-id="9qhSgJhhcrYBOB7K2rUFwk"><path d="M18 6 6 18M6 6l12 12" data-page-node-id="LItAqQxgVIULMnphn87UdX"/></svg>
    </button>
  </div>
  <div class="drawer-body" id="drawerBody" data-page-node-id="LWr36Jm17z5B6aRN2aXnFL"></div>
</aside>
<div class="toast" id="toast" data-page-node-id="W23ntXA5KBwzlNfM1BX6PF"></div>

<script>
(function(){
"use strict";
var $=function(id){return document.getElementById(id);};
var TOKEN_KEY="aiops_token";
var TOKEN=(function(){
  var q=new URLSearchParams(location.search).get("token");
  if(q){try{sessionStorage.setItem(TOKEN_KEY,q);}catch(e){}return q;}
  try{return sessionStorage.getItem(TOKEN_KEY)||"";}catch(e){return "";}
})();
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c];});}
function toast(msg){var t=$("toast");t.textContent=msg;t.classList.add("show");clearTimeout(t._x);t._x=setTimeout(function(){t.classList.remove("show");},2400);}
function fmtTime(ts){if(!ts)return "";var d=new Date(ts);if(isNaN(d))return "";var p=function(n){return String(n).padStart(2,"0");};return d.getFullYear()+"-"+p(d.getMonth()+1)+"-"+p(d.getDate())+" "+p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds());}
function fmtUptime(s){if(s==null||isNaN(s))return "未知";var d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return d>0?(d+" 天 "+h+" 小时"):(h>0?(h+" 小时 "+m+" 分"):(m+" 分"));}
var state={alerts:[],cases:[],actions:[],alertFilter:"all",caseFilter:"all",alertErr:null,caseErr:null,actionErr:null,view:"desk",overview:null,ovErr:null,single:null};
var ROLE={review_dispatch:"调度岗",dispatch:"调度岗",diagnosis:"诊断岗",remediation:"处置岗",action_executor:"处置岗",closure:"复盘岗"};

function api(path,opt){
  var o=opt||{},headers={};
  for(var k in (o.headers||{}))headers[k]=o.headers[k];
  if(TOKEN)headers["X-Access-Token"]=TOKEN;
  return fetch(path,{method:o.method||"GET",headers:headers,body:o.body}).then(function(r){
    if(r.status===401||r.status===403)throw new Error("鉴权失败（401）：令牌不对或已失效");
    return r.json().then(function(d){if(!r.ok)throw new Error(d.detail||("HTTP "+r.status));return d;});
  });
}

/* ---------- 抽屉 ---------- */
function openDrawer(title,html){
  $("drawerTitle").textContent=title;
  $("drawerBody").innerHTML=html;
  $("drawer").classList.add("show");$("drawer").setAttribute("aria-hidden","false");
  $("mask").classList.add("show");
  $("drawerClose").focus();
}
function closeDrawer(){
  $("drawer").classList.remove("show");$("drawer").setAttribute("aria-hidden","true");
  $("mask").classList.remove("show");
}
$("drawerClose").onclick=closeDrawer;
$("mask").onclick=function(){closeDrawer();$("sider").setAttribute("data-open","0");$("menuBtn").setAttribute("aria-expanded","false");};
document.addEventListener("keydown",function(e){if(e.key==="Escape"){closeDrawer();}});

/* ---------- 视图切换（不跳页） ---------- */
var VIEWS=["desk","alerts","multi","single","trace","actions","settings"];
window.setView=null;
function setView(v,writeHash){
  if(VIEWS.indexOf(v)<0)v="desk";
  state.view=v;
  VIEWS.forEach(function(x){if($("view-"+x))$("view-"+x).hidden=(x!==v);});
  document.querySelectorAll(".menu a[data-view]").forEach(function(a){
    if(a.getAttribute("data-view")===v)a.setAttribute("aria-current","true");else a.removeAttribute("aria-current");
  });
  if(writeHash!==false&&location.hash!=="#/"+v)history.replaceState(null,"","#/"+v);window.setView=setView;
}
document.querySelectorAll(".menu a[data-view]").forEach(function(a){
  a.onclick=function(e){e.preventDefault();setView(a.getAttribute("data-view"));closeSider();};
});
document.querySelectorAll("[data-goto]").forEach(function(b){
  b.onclick=function(){setView(b.getAttribute("data-goto"));};
});
function closeSider(){$("sider").setAttribute("data-open","0");$("mask").classList.remove("show");$("menuBtn").setAttribute("aria-expanded","false");}
$("menuBtn").onclick=function(){
  var open=$("sider").getAttribute("data-open")==="1";
  $("sider").setAttribute("data-open",open?"0":"1");
  $("mask").classList.toggle("show",!open);
  $("menuBtn").setAttribute("aria-expanded",open?"false":"true");
};
if(window.matchMedia("(max-width:960px)").matches)$("menuBtn").style.display="inline-flex";

/* ---------- 头部 ---------- */
function loadMeta(){
  api("/health").then(function(d){
    $("envTag").textContent="环境 "+(d.env||"未知");
    $("version").textContent=d.version||"未知";
    $("uptime").textContent=fmtUptime(d.uptime_s);
    $("llm").textContent=d.llm_configured?"已配置":"未配置";
  }).catch(function(){$("envTag").textContent="环境 取不到";$("version").textContent="取不到";});
  api("/api/overview").then(function(d){
    state.overview=d;state.ovErr=null;setTimeout(loadResourceHistory,0);
    var t=d.targets||{},total=t.total,down=t.down;
    $("srcProm").textContent=(total==null)?"未接入":(total===0?"无抓取目标":(down>0?(down+"/"+total+" 个目标失联"):(total+" 个目标正常")));
    $("srcTickets").textContent=(d.tickets_dir||"tickets");
    renderOverview();
  }).catch(function(e){
    state.overview=null;state.ovErr=e.message;
    $("srcProm").textContent="取不到";$("srcTickets").textContent="取不到";
    renderOverview();
  });
}
$("token").value=TOKEN;
$("tokenSave").onclick=function(){
  try{sessionStorage.setItem(TOKEN_KEY,$("token").value.trim());}catch(e){}
  toast("已保存，正在重载");setTimeout(function(){location.reload();},350);
};

/* ---------- 筛选 ---------- */
function readFilters(){
  var q=new URLSearchParams(location.search);
  state.alertFilter=q.get("sev")||"all";
  state.caseFilter=q.get("status")||"all";
  document.querySelectorAll("#alertSeg button").forEach(function(b){b.setAttribute("aria-pressed",b.getAttribute("data-f")===state.alertFilter?"true":"false");});
  document.querySelectorAll("#caseSeg button").forEach(function(b){b.setAttribute("aria-pressed",b.getAttribute("data-f")===state.caseFilter?"true":"false");});
}
function writeFilters(){
  var q=new URLSearchParams(location.search);
  if(state.alertFilter==="all")q.delete("sev");else q.set("sev",state.alertFilter);
  if(state.caseFilter==="all")q.delete("status");else q.set("status",state.caseFilter);
  history.replaceState(null,"",location.pathname+(q.toString()?"?"+q.toString():"")+location.hash);
}
document.querySelectorAll("#alertSeg button").forEach(function(b){
  b.onclick=function(){state.alertFilter=b.getAttribute("data-f");writeFilters();readFilters();renderAlerts();};
});
document.querySelectorAll("#caseSeg button").forEach(function(b){
  b.onclick=function(){state.caseFilter=b.getAttribute("data-f");writeFilters();readFilters();renderCases();};
});

/* ---------- 指标 ---------- */
function setStat(id,subId,val,sub,failed){
  var el=$(id);
  if(failed){el.textContent="取不到";el.classList.add("fail");}else{el.textContent=val;el.classList.remove("fail");}
  $(subId).textContent=failed?"数据没拉到手":(sub||"");
}
function setBadge(id,v){
  var el=$(id);
  if(v==null){el.textContent="?";el.setAttribute("data-zero","1");return;}
  el.textContent=v;el.setAttribute("data-zero",v?"0":"1");
}
function sparkline(points){
  var valid=points.filter(function(p){return p[1]!=null&&Number.isFinite(p[1]);});
  if(valid.length<2)return '<span class="note">无足够历史数据</span>';
  var lo=Math.min.apply(null,valid.map(function(p){return p[1];})),hi=Math.max.apply(null,valid.map(function(p){return p[1];}));
  var start=points[0][0],span=points[points.length-1][0]-start||1;
  var paths=[],part=[];
  points.forEach(function(p){if(p[1]==null){if(part.length)paths.push(part.join(" "));part=[];}else part.push(((p[0]-start)/span*280).toFixed(1)+","+(56-(p[1]-lo)/(hi-lo||1)*48).toFixed(1));});
  if(part.length)paths.push(part.join(" "));
  return '<svg viewBox="0 0 280 64" role="img" aria-label="最近一小时真实指标趋势" style="width:100%;height:64px">'+paths.map(function(p){return '<polyline fill="none" stroke="#1677ff" stroke-width="2" points="'+p+'"/>';}).join("")+'</svg><div class="note">'+lo.toFixed(1)+' ～ '+hi.toFixed(1)+' · 最近一小时</div>';
}
async function loadResourceHistory(){
  var box=$("resourceHistory");if(!box)return;
  try{var d=await api("/api/overview/history");
    box.innerHTML=["cpu","memory","disk"].map(function(k){
      var m=d.metrics[k]||{},series=(m.series||[]);
      var body=series.map(function(row){
        var multi=series.length>1;
        return (multi?'<div class="note" style="margin-bottom:2px">'+esc(row.labels.instance||"全局汇总")+'</div>':'')+sparkline(row.points);
      }).join("")||'<div class="note">暂无历史数据</div>';
      return '<div class="card" style="box-shadow:none;background:rgba(255,255,255,.45)"><div class="card-body" style="padding:10px 12px">'+body+'</div></div>';
    }).join("");
  }catch(e){box.textContent="历史趋势暂不可用";}
}
function renderStats(){
  var firing=state.alerts.filter(function(a){return (a.status||"firing")==="firing";}).length;
  var pending=state.cases.filter(function(c){return c.status==="awaiting_approval";}).length;
  var closed=state.cases.filter(function(c){return c.status==="closed";}).length;
  var aFail=!!state.alertErr,cFail=!!state.caseErr,xFail=!!state.actionErr;
  setStat("sAlerts","sAlertsSub",firing,state.alerts.length+" 条告警，"+firing+" 条未恢复",aFail);
  setStat("sPending","sPendingSub",pending,pending?"有人在等这一步":"暂无待办",cFail);
  setStat("sClosed","sClosedSub",closed,state.cases.length+" 个工单，"+closed+" 个已关单",cFail);
  setStat("sActions","sActionsSub",state.actions.length,"可审批执行",xFail);
  setBadge("navAlerts",aFail?null:firing);
  setBadge("navCases",cFail?null:pending);
}

/* ---------- 告警 ---------- */
function sevTag(a){
  var firing=(a.status||"firing")==="firing";
  if(!firing)return '<span class="tag tag--success">已恢复</span>';
  return a.severity==="critical"?'<span class="tag tag--error">严重</span>':'<span class="tag tag--warning">警告</span>';
}
function alertRows(list,onPick){
  return list.map(function(a){
    return '<tr class="row-link" data-id="'+esc(a.id)+'"><td class="nowrap">'+sevTag(a)+'</td>'+
      '<td><div class="cell-title">'+esc(a.alertname||"unknown")+'</div><div class="cell-sub">'+esc(a.instance||a.service||"未知实例")+'</div></td>'+
      '<td><div class="cell-sub">'+esc(a.summary||a.description||"")+'</div></td>'+
      '<td class="col-num mono cell-sub">'+esc(fmtTime(a.received_at))+'</td>'+
      (onPick?'<td class="right"><button class="btn btn--sm" type="button" data-pick="'+esc(a.id)+'">详情</button>'+
        '<button class="btn btn--sm btn--primary" type="button" data-diag="'+esc(a.id)+'" style="margin-left:6px">诊断</button></td>':'')+
      '</tr>';
  }).join("");
}
var alertPage=1;
function filteredAlerts(){
  return state.alerts.filter(function(a){
    var search=($("alertSearch")||{}).value||"";
    if(search&&!JSON.stringify([a.alertname,a.instance,a.service,a.summary]).toLowerCase().includes(search.toLowerCase()))return false;
    var since=($("alertSince")||{}).value;
    if(since&&new Date(a.received_at)<new Date(since))return false;
    var status=($("alertStatus")||{}).value;
    if(status&&status!=="all"&&a.status!==status)return false;
    var f=state.alertFilter;
    if(f==="all")return true;
    if(f==="firing"||f==="resolved")return (a.status||"firing")===f;
    return a.severity===f;
  });
}
function emptyBox(title,sub,html){
  return '<div class="empty"><div>'+esc(title)+'</div>'+(sub?'<div class="sub">'+esc(sub)+'</div>':'')+(html?'<div class="act">'+html+'</div>':'')+'</div>';
}
function renderAlerts(){
  if(state.alertErr){failBox($("alertsRegion"),"alerts");return;}
  var all=filteredAlerts(),pages=Math.max(1,Math.ceil(all.length/10));
  alertPage=Math.min(alertPage,pages);
  var list=all.slice((alertPage-1)*10,alertPage*10);
  var full=$("alertsRegion");
  if(!state.alerts.length){
    full.innerHTML=emptyBox("暂无告警落盘","Alertmanager 的 webhook 指向本服务后，告警会出现在这里",'<button class="btn btn--sm" type="button" id="demoBtn2">查看隔离演示</button>');
    var b=$("demoBtn2");if(b)b.onclick=demoAlerts;
  }else if(!list.length){
    full.innerHTML=emptyBox("当前筛选下没有告警","",'<button class="btn btn--sm" type="button" id="clearAlertFilter">看全部</button>');
    $("clearAlertFilter").onclick=function(){state.alertFilter="all";writeFilters();readFilters();renderAlerts();};
  }else{
    full.innerHTML='<div class="table-wrap"><table><thead><tr><th>级别</th><th>告警</th><th>摘要</th><th>接收时间</th><th class="right">操作</th></tr></thead><tbody>'+alertRows(list,true)+'</tbody></table></div>';
  }
  var pager=document.createElement("div");pager.className="form-row";
  pager.innerHTML='<button class="btn" id="alertPrev">上一页</button><span>'+alertPage+' / '+pages+' · 当前加载 '+all.length+' 条</span><button class="btn" id="alertNext">下一页</button>';
  full.appendChild(pager);
  $("alertPrev").disabled=alertPage<=1;$("alertNext").disabled=alertPage>=pages;
  $("alertPrev").onclick=function(){alertPage--;renderAlerts();};
  $("alertNext").onclick=function(){alertPage++;renderAlerts();};
  bindAlertRows(full);

  // 值班台的精简表
  var desk=$("deskAlerts");
  if(state.alertErr){failBox(desk,"alerts");return;}
  if(!state.alerts.length){
    desk.innerHTML=emptyBox("暂无告警","",'<button class="btn btn--link btn--sm" type="button" data-goto="alerts">去告警中心</button>');
    var g=desk.querySelector("[data-goto]");if(g)g.onclick=function(){setView("alerts");};
  }else{
    desk.innerHTML='<div class="table-wrap"><table><thead><tr><th>级别</th><th>告警</th><th>摘要</th><th>接收时间</th></tr></thead><tbody>'+
      alertRows(state.alerts.slice(0,6),false)+'</tbody></table></div>';
  }
  bindAlertRows(desk);
}
function bindAlertRows(box){
  box.querySelectorAll("tr.row-link").forEach(function(tr){
    tr.onclick=function(e){
      var t=e.target.closest("[data-pick],[data-diag]");
      if(!t){showAlert(tr.getAttribute("data-id"));return;}
    };
    var p=tr.querySelector("[data-pick]");if(p)p.onclick=function(){showAlert(tr.getAttribute("data-id"));};
    var d=tr.querySelector("[data-diag]");if(d)d.onclick=function(){confirmDiagnose(tr.getAttribute("data-id"));};
  });
}
function findAlert(id){return state.alerts.filter(function(a){return a.id===id;})[0];}

function showAlert(id){
  var a=findAlert(id);if(!a)return;
  var html='<div class="block"><h4>告警</h4><div class="kv">'+
    '<div class="k">名称</div><div>'+esc(a.alertname)+'</div>'+
    '<div class="k">实例</div><div class="mono">'+esc(a.instance||"-")+'</div>'+
    '<div class="k">服务</div><div>'+esc(a.service||"-")+'</div>'+
    '<div class="k">摘要</div><div>'+esc(a.summary||"-")+'</div>'+
    '<div class="k">详情</div><div>'+esc(a.description||"-")+'</div>'+
    '<div class="k">触发时间</div><div class="mono">'+esc(fmtTime(a.starts_at||a.received_at))+'</div>'+
    '<div class="k">来源</div><div>'+esc(a.source||"alertmanager")+'</div>'+
    '</div></div>'+
    '<div class="block"><h4>将发给三岗的诊断输入</h4><div class="code">'+esc(buildQuery(a))+'</div></div>'+
    '<div class="form-row"><button class="btn btn--primary" type="button" id="diagNow">发起三岗诊断</button><span class="note" id="diagNote">诊断会真实调用模型，约 30 到 90 秒，停在待人工审批</span></div>';
  setView("alerts");
  html+='<div class="block"><h4>关联工单</h4>'+state.cases.filter(function(c){return c.alert_id===a.id;}).map(function(c){return '<a href="/workbench?trace='+encodeURIComponent(c.case_id)+'">'+esc(c.case_id)+'</a>';}).join(" · ")+'</div><div id="alertHistory">实例趋势加载中…</div>';
  if($("alertDetail")){
    $("alertDetail").innerHTML=html;
    var detailButton=document.createElement("button");detailButton.className="btn btn--primary";detailButton.id="diagNow";detailButton.textContent="发起三岗诊断";
    $("alertDetail").appendChild(detailButton);
  }else openDrawer("告警详情 · "+a.alertname,html);
  api("/api/overview/history?instance="+encodeURIComponent(a.instance||"")).then(function(d){
    var target=$("alertHistory");if(!target)return;
    target.innerHTML='<h4>实例历史趋势</h4>'+["cpu","memory","disk","up"].map(function(k){return '<div class="block">'+esc(k)+(d.metrics[k].series||[]).map(function(row){return sparkline(row.points);}).join("")+(!d.metrics[k].available?'<div class="note">该实例暂无匹配数据，业务影响尚未验证</div>':'')+'</div>';}).join("");
  }).catch(function(){if($("alertHistory"))$("alertHistory").textContent="历史数据不可用";});
  $("diagNow").onclick=function(){runDiagnose(buildQuery(a),null,null,a.id);};
}
function buildQuery(a){
  var p=["【告警】"+(a.alertname||"未知告警")+"（"+(a.severity||"warning")+"）"];
  if(a.instance)p.push("实例："+a.instance);
  if(a.service)p.push("服务："+a.service);
  if(a.summary)p.push("摘要："+a.summary);
  if(a.description)p.push("详情："+a.description);
  p.push("请定位根因并给出可回滚的处置方案。");
  return p.join("\n");
}
function confirmDiagnose(id){
  var a=findAlert(id);if(!a)return;
  showAlert(id);
}
function renderLiveJob(job){
  var events=job.events||[];
  var html='<div class="note">工单 '+esc(job.case_id)+' · 展示真实岗位事件与工具观测</div>';
  ["review_dispatch","diagnosis","remediation"].forEach(function(role){
    var list=events.filter(function(e){return e.role===role;});
    var end=list.filter(function(e){return e.type==="role_finished"||e.type==="role_failed";}).pop();
    var run=job.result&&(job.result.role_runs||[]).filter(function(r){return (role==="review_dispatch"?r.role===role&&r.phase==="intake":r.role===role);}).pop();
    var status=end?(end.ok===false||end.type==="role_failed"?"失败":"已完成"):(run?(run.ok?"已完成":"失败"):(job.state==="running"&&list.length?"运行中":"等待交接"));
    var card=document.querySelector('[data-role-card="'+role+'"]');
    if(card){
      var indicator=card.querySelector(".role-indicator"),label=card.querySelector(".role-status"),body=card.querySelector(".role-body");
      indicator.dataset.state=status==="运行中"?"running":status==="失败"?"failed":status==="已完成"?"done":"idle";
      label.textContent=status;
      var input=run&&run.input?run.input:{};
      var output=run&&run.payload?run.payload:(end&&end.summary?{summary:end.summary}:{});
      var model=(end&&end.model)||(run&&run.model)||"";
      var elapsed=(end&&end.elapsed_ms)||(run&&run.elapsed_ms)||0;
      var content='<div class="note">'+(model?esc(model)+' · '+(elapsed/1000).toFixed(2)+' 秒':"模型与耗时将在岗位结束后显示")+'</div>';
      if(input.alert||input.instruction)content+='<details><summary>任务输入</summary><div class="code">'+esc(JSON.stringify(input,null,2))+'</div></details>';
      var steps=(run&&run.steps)||list.filter(function(e){return e.type==="agent_step";}).map(function(e){return e.step||{};});
      steps.forEach(function(step){content+='<div class="step"><b>'+esc(step.action||"最终结论")+'</b><div class="code">'+esc(JSON.stringify(step.action_input||{}))+'</div><div class="sm">'+esc(step.observation_summary||step.thought||"")+'</div></div>';});
      if(output&&Object.keys(output).length)content+='<details><summary>岗位输出</summary><div class="code">'+esc(JSON.stringify(output,null,2))+'</div></details>';
      if((end&&end.error)||(run&&run.error))content+='<div class="alert-box"><div>'+esc((end&&end.error)||(run&&run.error))+'</div></div>';
      body.innerHTML=content;
    }
    html+='<div class="block"><h4>'+esc(roleName(role))+' · '+status+'</h4>';
    list.forEach(function(e){
      if(e.type==="role_started")html+='<div class="sm">任务：'+esc(e.instruction)+'</div>';
      if(e.type==="agent_step"){
        var step=e.step||{};
        html+='<div class="step"><b>'+esc(step.action||"生成结论")+'</b>'+
          '<div class="code">'+esc(JSON.stringify(step.action_input||{}))+'</div>'+
          '<div class="sm">'+esc(step.observation_summary||"结构化结果生成中")+'</div></div>';
      }
    });
    if(end)html+='<div class="sm">'+esc(end.summary||end.error||"")+'</div><div class="note">'+esc(end.model||"模型未记录")+' · '+esc(((end.elapsed_ms||0)/1000).toFixed(2))+' 秒</div>';
    html+='</div>';
  });
  var result=job.result;
  if(result&&result.handoffs&&result.handoffs.length)html+='<div class="block"><h4>岗位交接</h4>'+result.handoffs.map(function(h){return '<div class="step">'+esc(roleName(h.from_role))+' → '+esc(roleName(h.to_role))+'<div class="sm">'+esc(h.instruction)+'</div></div>';}).join("")+'</div>';
  return html;
}
async function runDiagnose(query,btn,note,alertId){
  var b=btn||$("diagNow"),n=note||$("diagNote");
  if(b){b.disabled=true;b.textContent="诊断中…";}
  try{
    var job=await api("/api/team/jobs",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({query:query,alert_id:alertId||""})});
    if(n)n.textContent="正在运行："+job.case_id;
    openDrawer("三岗实时进度",renderLiveJob(job));
    while(job.state==="running"){
      await new Promise(function(resolve){setTimeout(resolve,1000);});
      job=await api("/api/team/jobs/"+encodeURIComponent(job.case_id));
      openDrawer("三岗实时进度",renderLiveJob(job));
    }
    if(job.result){load();showTrace(job.case_id);if(n)n.textContent="工单："+job.case_id;}
    else throw new Error(job.error||"任务未完成");
  }catch(e){if(n)n.textContent=e.message;toast("诊断进度："+e.message);}
  finally{if(b){b.disabled=false;b.textContent="发起三岗诊断";}}
}
$("teamRunBtn").onclick=function(){
  var q=($("teamQuery").value||"").trim();
  if(!q){toast("先写一句告警或现象描述");$("teamQuery").focus();return;}
  runDiagnose(q,$("teamRunBtn"),$("teamRunNote"));
};
var DEMO=[
  {alertname:"HighCPUUsage",severity:"critical",instance:"47.99.2.222:9100",service:"checkout-service",summary:"容器 CPU 使用率持续 15 分钟高于 90%",description:"checkout-service 主容器 CPU 达 94%，P99 从 180ms 升到 1.9s。"},
  {alertname:"PodCrashLoopBackOff",severity:"warning",instance:"sockshop/carts-db-1",service:"carts-db",summary:"Pod 反复重启（5 分钟 7 次）",description:"carts-db 容器退出码 137，疑似 OOMKilled。"},
  {alertname:"InstanceDown",severity:"critical",instance:"47.99.2.222:9100",service:"node-exporter",summary:"抓取目标不可达",description:"node-exporter 已 2 分钟无响应，up{job=node} == 0。"}
];
function demoAlerts(){
  openDrawer("演示数据 · synthetic_fixture",'<div class="note">仅供界面预览，不写入告警、不触发诊断或执行。</div>'+
    DEMO.map(function(d){return '<div class="block"><h4>'+esc(d.alertname)+'</h4><div>'+esc(d.description)+'</div><span class="tag">synthetic_fixture</span></div>';}).join(""));
}
$("demoBtn").onclick=demoAlerts;

/* ---------- 工单 ---------- */
function caseTag(c){
  var m={executing:["执行中","tag--processing"],verifying:["待验证","tag--warning"],failed:["执行失败","tag--error"],rejected:["已拒绝","tag--error"],cancelled:["已取消","tag--default"],awaiting_approval:["待审批","tag--warning"],closed:["已关单","tag--success"],running:["处理中","tag--processing"],aborted:["已中止","tag--default"]};
  var x=m[c.status]||[c.status||"未知","tag tag--default"];
  return '<span class="tag '+x[1]+'">'+esc(x[0])+'</span>';
}
function caseRows(list){
  return list.map(function(c){
    var q=String(c.query||c.alert||"");
    var desc=q.length>46?q.slice(0,46)+"…":q;
    return '<tr class="row-link" data-id="'+esc(c.case_id)+'"><td class="col-num mono">'+esc(c.case_id)+'</td>'+
      '<td><div class="cell-title">'+esc(desc)+'</div><div class="cell-sub">关联告警：'+esc(c.alert_id||"未关联")+' · 负责人：'+esc(c.owner||"未分配")+'</div></td>'+
      '<td class="nowrap">'+caseTag(c)+'</td>'+
      '<td class="col-num mono cell-sub">'+esc(fmtTime(c.updated_at||c.created_at||c.started_at))+'</td>'+
      '<td class="right"><button class="btn btn--sm" type="button" data-trace="'+esc(c.case_id)+'">看轨迹</button></td></tr>';
  }).join("");
}
function renderCases(){
  if(state.caseErr){failBox($("casesRegion"),"cases");failBox($("deskCases"),"cases");return;}
  var list=state.cases.filter(function(c){return state.caseFilter==="all"||c.status===state.caseFilter;});
  var full=$("casesRegion");
  if(!state.cases.length){
    full.innerHTML=emptyBox("还没有工单","在告警中心选一条告警发起诊断，三岗跑完会落在这里",'<button class="btn btn--sm" type="button" data-goto="alerts">去告警中心</button>');
    var g=full.querySelector("[data-goto]");if(g)g.onclick=function(){setView("alerts");};
  }else if(!list.length){
    full.innerHTML=emptyBox("当前筛选下没有工单","",'<button class="btn btn--sm" type="button" id="clearCaseFilter">看全部</button>');
    $("clearCaseFilter").onclick=function(){state.caseFilter="all";writeFilters();readFilters();renderCases();};
  }else{
    full.innerHTML='<div class="table-wrap"><table><thead><tr><th>工单号</th><th>触发描述</th><th>状态</th><th>更新时间</th><th class="right">操作</th></tr></thead><tbody>'+caseRows(list)+'</tbody></table></div>';
  }
  bindCaseRows(full);

  var desk=$("deskCases");
  if(!state.cases.length){
    desk.innerHTML=emptyBox("还没有工单","",'<button class="btn btn--link btn--sm" type="button" data-goto="alerts">去告警中心发起诊断</button>');
    var g2=desk.querySelector("[data-goto]");if(g2)g2.onclick=function(){setView("alerts");};
  }else{
    desk.innerHTML='<div class="table-wrap"><table><thead><tr><th>工单号</th><th>触发描述</th><th>状态</th><th>更新时间</th></tr></thead><tbody>'+
      caseRows(state.cases.slice(0,6)).replace(/<td class="right">.*?<\/td>/g,"")+'</tbody></table></div>';
    bindCaseRows(desk);
  }
}
function bindCaseRows(box){
  box.querySelectorAll("tr.row-link").forEach(function(tr){
    var t=tr.querySelector("[data-trace]");
    tr.onclick=function(){showTrace(tr.getAttribute("data-id"));};
    if(t)t.onclick=function(e){e.stopPropagation();showTrace(tr.getAttribute("data-id"));};
  });
}

/* ---------- 轨迹（抽屉内） ---------- */
function roleName(r,phase){if(phase==="closure")return "复盘岗";return ROLE[r]||r||"岗位";}
function renderTrace(c){
  var html='<div class="kv" style="grid-template-columns:76px minmax(0,1fr)">'+
    '<div class="k">工单号</div><div class="mono">'+esc(c.case_id)+'</div>'+
    '<div class="k">状态</div><div>'+caseTag(c)+'</div>'+
    '<div class="k">创建</div><div class="mono">'+esc(fmtTime(c.updated_at||c.created_at||c.started_at))+'</div>'+
    '<div class="k">描述</div><div>'+esc(String(c.query||c.alert||"-"))+'</div>'+
    '</div>';
  if(ACTIONABLE(c.status))html+=renderWorkflow(c);
  var runs=c.role_runs||[];
  if(runs.length){
    html+='<div class="block"><h4>岗位轨迹（'+runs.length+' 步）</h4><ul class="timeline">';
    runs.forEach(function(r){
      var ok=r.ok==null?"":(r.ok?"1":"0");
      html+='<li data-ok="'+ok+'"><span class="role">'+esc(roleName(r.role,r.phase))+'</span>'+
        '<span class="when">'+esc(r.phase||"")+'</span>'+
        '<div class="sm">'+esc(r.summary||((r.output_refs||[]).join("、"))||"")+'</div>'+
        '<div class="note">模型：'+esc(r.model||"旧工单未记录")+' · '+esc(((r.elapsed_ms||0)/1000).toFixed(2))+' 秒 · '+esc(r.tokens||0)+' tokens</div>'+
        '<details><summary>岗位输入与输出</summary><div class="code">'+esc(JSON.stringify({input:r.input||{},output:r.payload||{}},null,2))+'</div></details>'+
        (r.steps||[]).map(function(step){return '<details><summary>'+esc(step.action||"结论")+'</summary><div class="code">'+esc(JSON.stringify(step.action_input||{},null,2))+'</div><div class="sm">'+esc(step.observation_summary||"")+'</div></details>';}).join("")+
        (r.error?'<div class="sm">错误：'+esc(r.error)+'</div>':'')+
        (r.stop_reason?'<div class="sm">停止原因：'+esc(r.stop_reason)+'</div>':'')+
        '</li>';
    });
    html+='</ul></div>';
  }
  if((c.handoffs||[]).length){
    html+='<div class="block"><h4>任务交接</h4>'+c.handoffs.map(function(h){return '<div class="step">'+esc(roleName(h.from_role))+' → '+esc(roleName(h.to_role))+'<div class="sm">'+esc(h.instruction)+'</div></div>';}).join("")+'</div>';
  }
  html+='<div class="block"><a class="btn btn--sm" href="/trace?case='+encodeURIComponent(c.case_id)+'" target="_blank" rel="noreferrer">完整轨迹回放（新窗口）</a></div>';
  var dg=c.diagnosis;
  if(dg&&(dg.root_cause||dg.summary||(dg.findings||[]).length)){
    var fnd=(dg.findings||[]).map(function(f){
      var claim=f.claim||f.text||f.summary||"";
      var refs=(f.support_evidence_refs||[]).join("、");
      return '<div class="sm">· '+esc(claim)+(refs?' <span class="mono">← '+esc(refs)+'</span>':'')+'</div>';
    }).join("");
    html+='<div class="block"><h4>诊断结论</h4>'+
      '<div class="txt">'+esc(dg.root_cause||dg.summary||"（无）")+'</div>'+
      (fnd?'<div style="margin-top:6px">'+fnd+'</div>':'')+
      '<div class="kv"><div class="k">置信度</div><div class="mono">'+esc(dg.confidence==null?"-":dg.confidence)+'</div>'+
      (dg.risk?'<div class="k">风险</div><div>'+esc(dg.risk)+'</div>':'')+'</div></div>';
  }
  if(dg&&(dg.evidence||[]).length)html+='<details class="block"><summary>模型整理的证据与待验证项（需结合真实工具观测核实）</summary><div class="code">'+esc(JSON.stringify({evidence:dg.evidence,unverified:dg.unverified||[]},null,2))+'</div></details>';
  var rm=c.remediation;
  if(rm&&(rm.steps||[]).length){
    html+='<div class="block"><h4>处置方案</h4>';
    (rm.steps||[]).forEach(function(s,i){
      html+='<div class="step"><div class="cell-title">'+esc(s.id||("S"+(i+1)))+' · '+esc(s.title||s.action||"")+'</div>'+
        '<div class="code" style="margin-top:4px">'+esc(s.command||"")+'</div>'+
        (s.why?'<div class="sm">理由：'+esc(s.why)+'</div>':'')+
        '<div class="sm">回滚：'+esc(s.rollback||"未填写")+'</div></div>';
    });
    html+='<div class="kv"><div class="k">风险等级</div><div>'+esc(rm.risk||"-")+'</div>'+
      '<div class="k">需审批</div><div>'+(rm.requires_approval?"是":"否")+'</div></div></div>';
  }
  if(rm&&(rm.execution_records||[]).length){
    html+='<details class="block"><summary>命令执行记录（exit=0 不等于业务恢复）</summary><div class="code">'+
      esc(JSON.stringify(rm.execution_records,null,2))+'</div></details>';
  }
  if(!ACTIONABLE(c.status))return html+renderWorkflow(c);
  return html;
}

/* ---------- 审批执行闭环 ---------- */
function ACTIONABLE(st){return ["awaiting_approval","approved","verifying","failed"].indexOf(st)>=0;}
var WF_STEPS=[["awaiting_approval","待审批"],["approved","已批准"],["executing","执行中"],["verifying","待验证"],["closed","已完成"]];
var WF_SIDE={failed:"执行失败",rejected:"已拒绝",cancelled:"已取消"};
function actorName(){try{return sessionStorage.getItem("aiops_actor")||"";}catch(e){return "";}}
function setActor(v){try{sessionStorage.setItem("aiops_actor",v);}catch(e){}}

function renderWorkflow(c){
  var idx=-1,i;
  for(i=0;i<WF_STEPS.length;i++){if(WF_STEPS[i][0]===c.status){idx=i;break;}}
  var html='<div class="block"><h4>审批与执行</h4>';
  html+='<ol class="steps">';
  for(i=0;i<WF_STEPS.length;i++){
    var cls=idx<0?"todo":(i<idx?"done":(i===idx?"current":"todo"));
    html+='<li class="'+cls+'"><span class="dot"></span><span class="lab">'+esc(WF_STEPS[i][1])+'</span></li>';
  }
  html+='</ol>';
  if(WF_SIDE[c.status]){
    html+='<div class="wf-banner">当前状态：'+esc(WF_SIDE[c.status])+'，这条链已终止，需要重新提工单。</div>';
  }
  var actor=actorName();
  if(["awaiting_approval","approved","verifying","failed"].indexOf(c.status)>=0){
    html+='<div class="field" style="max-width:240px"><label for="wfActor">操作人（写入审计）</label>'+
      '<input class="input input--sm" id="wfActor" value="'+esc(actor)+'" placeholder="姓名或工号"></div>';
  }
  if(c.status==="awaiting_approval"){
    html+='<div class="form-row"><button class="btn btn--primary" type="button" id="wfApprove">批准</button>'+
      '<button class="btn" type="button" id="wfReject">拒绝</button>'+
      '<button class="btn" type="button" id="wfCancel">取消工单</button></div>'+
      '<div class="note">批准只记录审批，不会执行任何命令。</div>';
  }else if(c.status==="approved"||c.status==="failed"){
    var cmd=((c.remediation||{}).steps||[{}])[0].command||"";
    html+='<div class="form-row"><button class="btn btn--primary" type="button" id="wfExec" data-cmd="'+esc(cmd)+'">'+
      (c.status==="failed"?"重试执行":"执行处置命令")+'</button>'+
      '<span class="note">只允许白名单动作；未开执行开关时为演练模式</span></div>';
  }else if(c.status==="verifying"){
    html+='<div class="note" style="margin-bottom:6px">命令跑完不等于故障恢复：请填监控或接口结果作为验证依据，缺依据不允许关单。</div>'+
      '<div class="form-row"><div class="field"><label for="verRate">错误率</label><input class="input input--sm" id="verRate" placeholder="如 0.2%"></div>'+
      '<div class="field"><label for="verNote">验证依据</label><input class="input input--sm" id="verNote" placeholder="如 /cart 返回 200，P99 210ms"></div></div>'+
      '<div class="form-row"><button class="btn btn--primary" type="button" id="wfPass">验证通过并关单</button>'+
      '<button class="btn" type="button" id="wfFail">验证不通过</button></div>';
  }else if(c.status==="closed"){
    html+='<div class="wf-banner ok">已完成：复盘报告已归档。</div>';
  }
  var tr=c.transitions||[];
  html+='<div class="note" style="margin-top:10px">状态迁移记录（'+tr.length+' 条）</div>';
  if(!tr.length){
    html+='<div class="note">暂无记录：这张工单是旧版本创建的，之后每次操作都会留痕。</div>';
  }else{
    html+='<div class="table-wrap"><table class="mini"><thead><tr><th>时间</th><th>迁移</th><th>操作人</th><th>动作</th><th>说明 / 结果</th></tr></thead><tbody>';
    tr.slice().reverse().forEach(function(t){
      var res=t.result?(" · exit="+(t.result.exit_code==null?"-":t.result.exit_code)+(t.result.dry_run?"（演练）":"")):"";
      var ver=t.verification?(" · 验证："+Object.keys(t.verification).map(function(k){return k+"="+t.verification[k];}).join("，")):"";
      html+='<tr><td class="mono nowrap">'+esc(fmtTime(t.at))+'</td>'+
        '<td class="nowrap">'+esc(t.from)+' → '+esc(t.to)+'</td>'+
        '<td>'+esc(t.actor||"-")+'</td><td>'+esc(t.action||"-")+'</td>'+
        '<td>'+esc((t.detail||"")+res+ver)+'</td></tr>';
    });
    html+='</tbody></table></div>';
  }
  html+='</div>';
  return html;
}

function wfActor(){
  var el=$("wfActor");
  var v=el?el.value.trim():actorName();
  if(!v){toast("先填操作人");if(el)el.focus();return "";}
  setActor(v);
  return v;
}
function wfPost(caseId,path,body){
  return api("/api/team/"+encodeURIComponent(caseId)+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
}
function wfApprove(caseId){
  var a=wfActor();if(!a)return;
  var b=$("wfApprove");b.disabled=true;b.innerHTML='<span class="spin"></span>批准中';
  wfPost(caseId,"/approval",{actor:a,note:"工作台批准"})
    .then(function(){toast("已批准，等待执行");load();showTrace(caseId);})
    .catch(function(e){toast("批准失败："+e.message);b.disabled=false;b.textContent="批准";});
}
function wfDecide(caseId,decision){
  var a=wfActor();if(!a)return;
  var reason=prompt(decision==="rejected"?"拒绝原因":"取消原因");
  if(!reason||!reason.trim())return;
  wfPost(caseId,"/decision",{decision:decision,actor:a,reason:reason.trim()})
    .then(function(){toast(decision==="rejected"?"已拒绝":"已取消");load();showTrace(caseId);})
    .catch(function(e){toast("操作失败："+e.message);});
}
function wfExec(caseId,cmd){
  var mt=/^\s*docker\s+(restart|start|stop)\s+([A-Za-z0-9][A-Za-z0-9_.-]*)\s*$/.exec(cmd||"");
  if(!mt){toast("该方案不是白名单动作，无法一键执行");return;}
  var action={restart:"restart_container",start:"start_container",stop:"stop_container"}[mt[1]];
  var a=wfActor();if(!a)return;
  if(!confirm("即将执行："+cmd+"\n操作人："+a+"\n\n确认执行？"))return;
  var b=$("wfExec");b.disabled=true;b.innerHTML='<span class="spin"></span>执行中';
  wfPost(caseId,"/execution",{actor:a,action:action,params:{container:mt[2]},note:"工作台执行"})
    .then(function(d){
      var r=d.execution||{};
      toast(r.dry_run?"演练模式：命令未真正执行":("已执行，exit="+r.exit_code));
      load();showTrace(caseId);
    }).catch(function(e){toast("执行失败："+e.message);b.disabled=false;b.textContent="重试执行";});
}
function wfVerify(caseId,passed){
  var a=wfActor();if(!a)return;
  var rate=($("verRate")||{}).value||"",note=($("verNote")||{}).value||"";
  if(passed&&!rate.trim()&&!note.trim()){toast("验证通过必须填依据");return;}
  var v={error_rate:rate.trim()||"未填",result:note.trim()||"未填",checked_by:a,checked_at:new Date().toISOString()};
  var btn=$(passed?"wfPass":"wfFail");btn.disabled=true;btn.innerHTML='<span class="spin"></span>处理中';
  wfPost(caseId,"/verification",{actor:a,verification:v,passed:passed,note:note.trim()})
    .then(function(){toast(passed?"已关单":"已标记验证不通过");load();showTrace(caseId);})
    .catch(function(e){toast("操作失败："+e.message);btn.disabled=false;btn.textContent=passed?"验证通过并关单":"验证不通过";});
}

function showTrace(caseId){
  openDrawer("工单轨迹 · "+caseId,'<div class="empty"><div><span class="spin"></span>正在载入工单</div></div>');
  api("/api/team/"+encodeURIComponent(caseId)).then(function(c){
    openDrawer("工单轨迹 · "+caseId,renderTrace(c));
    if($("wfApprove"))$("wfApprove").onclick=function(){wfApprove(caseId);};
    if($("wfReject"))$("wfReject").onclick=function(){wfDecide(caseId,"rejected");};
    if($("wfCancel"))$("wfCancel").onclick=function(){wfDecide(caseId,"cancelled");};
    if($("wfExec"))$("wfExec").onclick=function(){wfExec(caseId,$("wfExec").getAttribute("data-cmd"));};
    if($("wfPass"))$("wfPass").onclick=function(){wfVerify(caseId,true);};
    if($("wfFail"))$("wfFail").onclick=function(){wfVerify(caseId,false);};
  }).catch(function(e){
    openDrawer("工单轨迹 · "+caseId,'<div class="alert-box"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg><div><b>工单载入失败</b><div class="desc">'+esc(e.message)+'</div></div></div>');
  });
}

function showTrace(caseId){
  openDrawer("工单轨迹 · "+caseId,'<div class="empty"><div><span class="spin"></span>正在载入工单</div></div>');
  api("/api/team/"+encodeURIComponent(caseId)).then(function(c){
    openDrawer("工单轨迹 · "+caseId,renderTrace(c));
    if($("wfApprove"))$("wfApprove").onclick=function(){wfApprove(caseId);};
    if($("wfReject"))$("wfReject").onclick=function(){wfDecide(caseId,"rejected");};
    if($("wfCancel"))$("wfCancel").onclick=function(){wfDecide(caseId,"cancelled");};
    if($("wfExec"))$("wfExec").onclick=function(){wfExec(caseId,$("wfExec").getAttribute("data-cmd"));};
    if($("wfPass"))$("wfPass").onclick=function(){wfVerify(caseId,true);};
    if($("wfFail"))$("wfFail").onclick=function(){wfVerify(caseId,false);};
  }).catch(function(e){
    openDrawer("工单轨迹 · "+caseId,'<div class="alert-box"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg><div><b>工单载入失败</b><div class="desc">'+esc(e.message)+'</div></div></div>');
  });
}

/* ---------- 单岗诊断 ---------- */
function yuan(usd){return "￥"+(Number(usd||0)*7.2).toFixed(4);}
function renderSingleResult(d){
  var dg=d.diagnosis||{};
  var steps=d.steps||[];
  var html='<div class="kv" style="grid-template-columns:76px minmax(0,1fr)">'+
    '<div class="k">运行号</div><div class="mono">'+esc(d.run_id)+'</div>'+
    '<div class="k">状态</div><div>'+esc(d.status||"-")+'</div>'+
    '<div class="k">模型</div><div>'+esc(d.model||"-")+'</div>'+
    '<div class="k">耗时</div><div class="mono">'+esc(((d.elapsed_ms||0)/1000).toFixed(2))+' 秒</div>'+
    '<div class="k">用量</div><div class="mono">'+esc(d.total_tokens||0)+' tokens · '+yuan(d.total_cost_usd)+'</div>'+
    '</div>';
  if(dg.root_cause||dg.suggested_action){
    html+='<div class="block"><h4>结论</h4><div class="txt">'+esc(dg.root_cause||"（无根因）")+'</div>'+
      '<div class="kv"><div class="k">置信度</div><div class="mono">'+esc(dg.confidence==null?"-":dg.confidence)+'</div>'+
      '<div class="k">风险</div><div>'+esc(dg.risk||"-")+'</div>'+
      (dg.suggested_action?'<div class="k">建议动作</div><div>'+esc(dg.suggested_action)+'</div>':'')+'</div>'+
      ((dg.evidence||[]).length?'<div style="margin-top:6px">'+dg.evidence.map(function(e){return '<div class="sm">· '+esc(e)+'</div>';}).join("")+'</div>':'')+
      '</div>';
  }
  if(steps.length){
    html+='<div class="block"><h4>ReAct 步骤（'+steps.length+' 步）</h4><ul class="timeline">';
    steps.forEach(function(s){
      html+='<li data-ok="1"><span class="role">第 '+esc(s.index)+' 步 · '+esc(s.action||"-")+'</span>'+
        '<span class="when">'+esc(((s.latency_ms||0)/1000).toFixed(2))+' 秒</span>'+
        (s.thought?'<div class="sm">想：'+esc(s.thought)+'</div>':'')+
        (s.action_input?'<div class="code" style="margin-top:4px">'+esc(typeof s.action_input==="string"?s.action_input:JSON.stringify(s.action_input))+'</div>':'')+
        (s.observation_summary?'<div class="sm">看到：'+esc(s.observation_summary)+'</div>':'')+
        '</li>';
    });
    html+='</ul></div>';
  }
  if((d.notes||[]).length){
    html+='<div class="block"><h4>备注</h4>'+d.notes.map(function(n){return '<div class="sm">· '+esc(n)+'</div>';}).join("")+'</div>';
  }
  return html;
}
function showSingleTrace(data){
  var d=data&&data.steps?data:(data&&data.case?renderTeam:null);
  if(data&&data.case){showTeamSample(data.case);return;}
  openDrawer("单岗轨迹 · "+(data.run_id||"示例"),renderSingleResult(data));
}
function showTeamSample(caseObj){
  openDrawer("三岗轨迹 · "+(caseObj.case_id||"示例"),renderTrace(caseObj));
}
function runSingle(){
  var q=($("singleQuery").value||"").trim();
  if(!q){toast("先写一句问题描述");$("singleQuery").focus();return;}
  var b=$("singleRunBtn"),n=$("singleRunNote");
  b.disabled=true;b.innerHTML='<span class="spin"></span>诊断中…';
  n.textContent="单智能体正在自己想、自己调工具，只读不改。";
  api("/diagnose",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({query:q,max_steps:Math.max(1,Math.min(30,parseInt($("singleSteps").value||"8",10)))})})
    .then(function(d){
      state.single=d;
      $("singleResultCard").hidden=false;
      $("singleMeta").innerHTML='<span class="tag tag--processing">'+esc(d.status||"完成")+'</span> <span class="mono">'+esc(((d.elapsed_ms||0)/1000).toFixed(2))+' 秒</span>';
      $("singleResult").innerHTML=renderSingleResult(d);
      n.textContent="完成，共 "+(d.steps||[]).length+" 步。";
      toast("单岗诊断完成");
      renderTraceRegion();
    })
    .catch(function(e){n.textContent="诊断失败："+e.message;toast("诊断失败："+e.message);})
    .then(function(){b.disabled=false;b.textContent="开始诊断";});
}
$("singleRunBtn").onclick=runSingle;

/* ---------- 轨迹回放 ---------- */
function renderTraceRegion(){
  var box=$("traceRegion");
  if(!box)return;
  var items=[];
  state.cases.forEach(function(c){
    items.push({id:c.case_id,title:c.case_id,kind:"三岗工单",sub:String(c.query||c.alert||""),status:c.status,created:c.created_at||c.started_at,type:"case"});
  });
  if(state.single){
    items.unshift({id:state.single.run_id,title:state.single.run_id,kind:"单岗运行",sub:String(state.single.query||""),status:"single",created:null,type:"single"});
  }
  if(!items.length){
    box.innerHTML=emptyBox("还没有可回放的轨迹","跑一次多岗或单岗诊断，或直接载入下面的示例",'<button class="btn btn--sm" type="button" id="sTeam">载入三岗示例</button> <button class="btn btn--sm" type="button" id="sSingle">载入单岗示例</button>');
    var a=$("sTeam"),b=$("sSingle");
    if(a)a.onclick=loadSampleTeam;if(b)b.onclick=loadSampleSingle;
    return;
  }
  var rows=items.map(function(it){
    var tag=it.type==="case"?caseTag({status:it.status}):'<span class="tag tag--processing">单岗</span>';
    return '<tr class="row-link"><td class="nowrap">'+tag+'</td>'+
      '<td><div class="cell-title">'+esc(it.title)+'</div><div class="cell-sub">'+esc(it.kind)+'</div></td>'+
      '<td><div class="cell-sub">'+esc(it.sub.length>46?it.sub.slice(0,46)+"…":it.sub)+'</div></td>'+
      '<td class="col-num mono cell-sub">'+esc(fmtTime(it.created))+'</td>'+
      '<td class="right"><button class="btn btn--sm" type="button" data-play="'+esc(it.id)+'" data-type="'+it.type+'">回放</button></td></tr>';
  }).join("");
  box.innerHTML='<div class="table-wrap"><table><thead><tr><th>类型</th><th>编号</th><th>描述</th><th>时间</th><th class="right">操作</th></tr></thead><tbody>'+rows+'</tbody></table></div>';
  box.querySelectorAll("[data-play]").forEach(function(btn){
    btn.onclick=function(e){
      e.stopPropagation();
      if(btn.getAttribute("data-type")==="case")showTrace(btn.getAttribute("data-play"));
      else showSingleTrace(state.single);
    };
  });
}
function loadSampleTeam(){
  fetch("/static/sample_team.json").then(function(r){return r.json();})
    .then(function(d){showTeamSample(d.case||d);}).catch(function(){toast("示例加载失败");});
}
function loadSampleSingle(){
  fetch("/static/sample_run.json").then(function(r){return r.json();})
    .then(function(d){showSingleTrace(d);}).catch(function(){toast("示例加载失败");});
}
$("sampleTeam").onclick=loadSampleTeam;
$("sampleSingle").onclick=loadSampleSingle;

/* ---------- 状态总览 ---------- */
var GRADE={ok:["正常","tag--success"],warn:["警告","tag--warning"],bad:["异常","tag--error"],unknown:["未知","tag tag--default"]};
function pct(v){return (v==null)?"—":(Number(v).toFixed(1)+"%");}
function metric(label,val,sub){
  return '<div class="metric"><div class="label">'+esc(label)+'</div>'+
    '<div class="value">'+esc(val)+'</div>'+
    (sub?'<div class="sub">'+esc(sub)+'</div>':'')+'</div>';
}
function renderOverview(){
  var box=$("overviewRegion"),m=$("ovMeta");
  if(state.ovErr){
    m.textContent="取不到";
    box.innerHTML='<div class="alert-box" style="margin:0"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>'+
      '<div><b>观测数据没拉到手</b><div class="desc">'+esc(state.ovErr)+'。Prometheus 未接入或超时时会这样，不影响告警与工单。</div></div></div>';
    return;
  }
  var d=state.overview;
  if(!d){
    m.textContent="读取中";
    box.innerHTML='<div class="skel skel--w3" style="margin:0 0 8px"></div><div class="skel skel--w2" style="margin:0"></div>';
    return;
  }
  var g=GRADE[d.grade]||GRADE.unknown;
  var h=d.host||{},t=d.targets||{};
  var alerts=d.alerts||[];
  m.innerHTML='<span class="tag '+g[1]+'">'+esc(g[0])+'</span> <span class="mono">'+esc(fmtTime(new Date(d.ts*1000).toISOString()))+'</span>';
  var html='<div class="group-label">主机资源</div><div class="stats">'+
    metric("CPU",pct(h.cpu_percent))+
    metric("内存",pct(h.mem_percent))+
    metric("磁盘",pct(h.disk_percent))+
    metric("运行时长",fmtUptime(h.uptime_s))+
    '</div>';
  html+='<div id="resourceHistory" class="stats">历史趋势加载中…</div>';
  var down=t.down_list||[];
  html+='<div class="group-label" style="margin-top:18px">平台状态</div><div class="stats">'+
    metric("抓取目标",(t.total==null?"—":t.total),t.total===0?"Prometheus 无目标":(t.down>0?(t.down+" 个失联"):"全部在线"))+
    metric("Prometheus 活跃告警",d.alerts_available===false?"未知":alerts.filter(function(a){return a.state==="firing";}).length,"实时监控规则")+
    metric("接入告警未恢复",state.alerts.filter(function(a){return a.source!=="synthetic_fixture"&&(a.status||"firing")==="firing";}).length,"接入告警未恢复")+
    metric("在线主机",(function(){var v=(d.online_hosts!=null)?d.online_hosts:(d.hosts?d.hosts.filter(function(x){return !x.down;}).length:null);return v==null?"未知":v;})(),"node-exporter 目标去重")+
    '</div>';
  if(down.length){
    html+='<div style="margin-top:12px"><div class="note" style="margin-bottom:4px">失联目标</div><div class="table-wrap"><table><thead><tr><th>job</th><th>instance</th></tr></thead><tbody>'+
      down.map(function(x){return '<tr><td>'+esc(x.job||"-")+'</td><td class="mono">'+esc(x.instance||"-")+'</td></tr>';}).join("")+
      '</tbody></table></div></div>';
  }
  if(alerts.length){
    html+='<div style="margin-top:12px"><div class="note" style="margin-bottom:4px">Prometheus 正在触发的告警</div><div class="table-wrap"><table><thead><tr><th>名称</th><th>级别</th><th>实例</th></tr></thead><tbody>'+
      alerts.map(function(a){
        var sev=a.severity||"warning";
        return '<tr><td>'+esc(a.name||a.alertname||"-")+'</td><td class="nowrap"><span class="tag '+(sev==="critical"?"tag--error":"tag--warning")+'">'+esc(sev)+'</span></td><td class="mono">'+esc(a.instance||"-")+'</td></tr>';
      }).join("")+'</tbody></table></div></div>';
  }
  if((h.cpu_percent==null&&h.mem_percent==null&&h.disk_percent==null)&&!down.length&&!alerts.length&&t.total===0){
    html+='<div class="note" style="margin-top:10px">Prometheus 已连通但还没有抓取目标，或指标为空。这不代表系统异常，只是没有观测数据。</div>';
  }
  box.innerHTML=html;
}

/* ---------- 白名单 ---------- */
function riskTag(r){
  var m={readonly:["只读","tag--success"],medium:["中","tag--warning"],high:["高","tag--error"]};
  var x=m[r]||[r||"未知","tag tag--default"];
  return '<span class="tag '+x[1]+'">'+esc(x[0])+'</span>';
}
function renderActions(){
  if(state.actionErr){failBox($("actionsRegion"),"actions");return;}
  if(!state.actions.length){$("actionsRegion").innerHTML=emptyBox("服务端未注册任何可执行动作","");return;}
  var rows=state.actions.map(function(a){
    return '<tr><td class="col-num mono">'+esc(a.action)+'</td><td>'+esc(a.label)+'</td>'+
      '<td class="nowrap">'+riskTag(a.risk)+'</td><td>'+esc(a.description||"")+'</td>'+
      '<td class="col-num mono">'+esc((a.params||[]).join(", "))+'</td></tr>';
  }).join("");
  $("actionsRegion").innerHTML='<div class="table-wrap"><table><thead><tr><th>动作</th><th>名称</th><th>风险</th><th>说明</th><th>参数</th></tr></thead><tbody>'+rows+'</tbody></table></div>';
}

/* ---------- 错误态 ---------- */
function failBox(box,which){
  var msg={alerts:"告警没拉到手",cases:"工单没拉到手",actions:"白名单没拉到手"}[which]||"数据没拉到手";
  var e={alerts:state.alertErr,cases:state.caseErr,actions:state.actionErr}[which]||"";
  box.innerHTML='<div class="alert-box"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>'+
    '<div><b>'+esc(msg)+'</b><div class="desc">'+esc(e)+'。确认服务在跑、系统设置中的令牌有效，然后重试。</div>'+
    '<div class="act" style="margin-top:8px"><button class="btn btn--sm" type="button" onclick="location.reload()">重试</button></div></div></div>';
}

/* ---------- 加载 ---------- */
var loading=false;
function load(){
  loading=true;
  $("ts").textContent="更新中…";
  var jobs=[
    api("/api/alerts/recent?limit=100").then(function(d){state.alerts=d.items||[];state.alertErr=null;})
      .catch(function(e){state.alerts=[];state.alertErr=e.message;}),
    api("/api/team/cases?limit=50").then(function(d){state.cases=d.cases||[];state.caseErr=null;})
      .catch(function(e){state.cases=[];state.caseErr=e.message;}),
    api("/api/actions/catalog").then(function(d){state.actions=d.actions||[];state.actionErr=null;})
      .catch(function(e){state.actions=[];state.actionErr=e.message;})
  ];
  Promise.all(jobs).then(function(){
    loading=false;
    renderStats();renderAlerts();renderCases();renderActions();renderOverview();renderTraceRegion();
    $("ts").textContent="更新于 "+fmtTime(new Date().toISOString());
  });
}
$("refresh").onclick=function(){loadMeta();load();toast("已刷新");};

/* ---------- 启动 ---------- */
readFilters();
setView((location.hash||"").replace("#/","")||"desk",false);
loadMeta();
load();
// 深链：?trace=<工单号> 直接打开轨迹抽屉（分享与答辩用）
(function(){
  var tid=new URLSearchParams(location.search).get("trace");
  if(tid)setTimeout(function(){showTrace(tid);},600);
})();
})();
</script>
<script>
document.addEventListener("DOMContentLoaded",function(){
  var get=function(id){return document.getElementById(id);};
  var region=get("alertsRegion"),wrap=document.createElement("div");
  wrap.className="alert-columns";region.parentNode.insertBefore(wrap,region);
  var left=document.createElement("div"),right=document.createElement("div");
  right.id="alertDetail";right.className="card-body block";right.style.minHeight="420px";right.textContent="选择一条告警查看详情";
  var filters=document.createElement("div");filters.className="form-row";
  filters.innerHTML='<input class="input" id="alertSearch" placeholder="搜索名称、实例或服务"><input class="input" type="datetime-local" id="alertSince" aria-label="接收时间起点"><select class="input" id="alertStatus"><option value="all">全部状态</option><option value="firing">未恢复</option><option value="resolved">已恢复</option></select>';
  left.appendChild(filters);left.appendChild(region);wrap.appendChild(left);wrap.appendChild(right);
  ["alertSearch","alertSince","alertStatus"].forEach(function(id){get(id).oninput=function(){alertPage=1;renderAlerts();};});
  var panel=document.createElement("section"); panel.id="view-settings";panel.className="view";panel.hidden=true;
  panel.innerHTML='<div class="card"><div class="card-body"><h2>系统设置</h2><p>访问令牌仅保存在当前浏览器会话中。模型密钥由服务器管理。</p><div id="settingsCredentials"></div><p>指标由服务器查询 Prometheus，浏览器使用同源接口。</p></div></div>';
  document.getElementById("view-desk").parentNode.appendChild(panel);
  var slot=document.getElementById("settingsCredentials");
  slot.appendChild(get("token"));slot.appendChild(get("tokenSave"));
  var nav=document.createElement("li");nav.innerHTML='<a href="#/settings">系统设置</a>';
  nav.firstChild.onclick=function(e){e.preventDefault();location.hash="#/settings";setView("settings");};
  document.querySelector(".menu").appendChild(nav);
  if(location.hash==="#/settings"&&typeof setView==="function"){get("token").style.display="block";get("tokenSave").style.display="inline-flex";setView("settings");}
});
window.addEventListener("hashchange",function(){if(typeof setView==="function"){var active=(location.hash||"").replace("#/","")||"desk";setView(active,false);getComputedStyle(document.body);document.getElementById("token").style.display=active==="settings"?"block":"none";document.getElementById("tokenSave").style.display=active==="settings"?"inline-flex":"none";}});
