const $ = id => document.getElementById(id);
const models = {
  first: ['首板缩量', [4, 6, 17, 15, 14, 12, 11, 12]],
  bear: ['连板首阴', [3, 4, 5, 7, 12, 17, 21, 15]],
  wick: ['炸板企稳', [4, 6, 9, 12, 10, 9, 10, 11]],
  wave: ['N 字回踩', [3, 6, 13, 18, 15, 11, 8, 10]]
};
let calendar, data, filter = '', selected, match, visible = [], requestId = 0;
const number = n => n.toFixed(2);
const pct = n => (n > 0 ? '+' : '') + number(n) + '%';
const color = n => n > 0 ? 'up' : n < 0 ? 'down' : '';
const badge = s => '<span class="badge '+s+'">'+s+'</span>';
const dateLabel = day => day.slice(5).replace('-', '/');

// 请求本机服务并保留服务端给出的错误原因。
async function api(path, method = 'GET') {
  const res = await fetch('/api/' + path, {method});
  if (!res.ok) throw Error((await res.json().catch(() => ({}))).detail || '请求失败 ' + res.status);
  return res.json();
}

function message(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
}

// 快速切换交易日时只接受最后一次查询的结果。
async function load() {
  const id = ++requestId;
  const day = $('date').value;
  $('older').disabled = $('date').selectedIndex === $('date').length - 1;
  $('newer').disabled = $('date').selectedIndex === 0;
  $('export').disabled = true;
  $('missing').hidden = true;
  $('coverage').textContent = '正在筛选…';
  $('empty').hidden = false;
  $('empty').textContent = $('coverage').textContent;
  $('table').replaceChildren();
  $('total').textContent = '…';
  $('content').hidden = true;
  $('placeholder').hidden = false;
  $('foot').textContent = '';
  data = null;
  drawModels();
  try {
    const result = await api('screen?day='+day);
    if (id !== requestId) return;
    data = result;
    $('coverage').textContent = '有效日线 '+data.count.toLocaleString()+' 只 · 参与筛选 '+data.eligible.toLocaleString()+' 只';
    $('missing').hidden = !data.missing.length;
    $('missing').textContent = data.missing.length + ' 只缺行情';
    $('foot').textContent = '数据来源  '+data.source+'　·　当日收盘后更新　·　止稳分为规则得分，未做收益验证。';
    drawModels();
    render();
  } catch (error) {
    if (id !== requestId) return;
    $('empty').textContent = error.message;
    $('coverage').textContent = '查询失败';
  }
}

// 四幅图为形态示意，卡片数量按股票去重。
function drawModels() {
  $('models').replaceChildren();
  for (const [key,[name,points]] of Object.entries(models)) {
    const count = data?.rows.filter(s => s.matches.some(m => m.key === key)).length;
    const button = document.createElement('button');
    button.className = 'model' + (filter === key ? ' active' : '');
    button.setAttribute('aria-pressed',filter === key);
    button.innerHTML = '<div><strong>'+name+'</strong><b>'+(count ?? '–')+'</b><small>只</small></div><canvas width="198" height="106" aria-hidden="true"></canvas>';
    button.onclick = () => {
      filter = filter === key ? '' : key;
      drawModels();
      render();
    };
    $('models').append(button);
    const ctx = button.querySelector('canvas').getContext('2d');
    const scale = 74 / Math.max(...points);
    points.forEach((p,i) => {
      const prev = points[i-1] ?? p-2;
      const y = 99 - Math.max(prev,p)*scale;
      const h = Math.max(4,Math.abs(prev-p)*scale);
      const tail = key === 'wick' && i===4 ? 24 : 8;
      ctx.fillStyle = p >= prev ? '#df6062' : '#16a48d';
      ctx.fillRect(12+i*24,y-tail,2,h+tail+7);
      ctx.fillRect(6+i*24,y,14,h);
    });
  }
}

// 多模型重叠的股票仅展示一行，保留可切换的形态。
function render() {
  if (!data) return;
  const signal = $('signal').value, term = $('search').value.trim().toUpperCase();
  visible = [];
  for (const stock of data.rows) {
    if (!(stock.name + stock.code).toUpperCase().includes(term)) continue;
    const matches = stock.matches.filter(m => (!filter || filter === m.key) &&
      (!signal || m.signal === signal));
    if (matches.length) visible.push({...stock, matches});
  }
  const compare = {
    score: (a,b) => b.matches[0].score - a.matches[0].score,
    days: (a,b) => a.matches[0].days - b.matches[0].days,
    volume: (a,b) => a.matches[0].shrink - b.matches[0].shrink
  };
  visible.sort(compare[$('sort').value]);
  $('total').textContent = visible.length;
  $('reset').hidden = !filter;
  $('export').disabled = !visible.length;
  $('empty').hidden = !!visible.length;
  $('empty').textContent = data.rows.length ? '当前筛选条件下没有匹配的股票' :
    '该交易日没有符合四种形态的股票';
  $('table').replaceChildren();
  for (const stock of visible) {
    const m = stock.matches[0];
    const tr = document.createElement('tr');
    tr.dataset.code = stock.code;
    const name = m.name + (stock.matches.length > 1 ? ' +'+(stock.matches.length-1) : '');
    tr.innerHTML = '<td><button><b></b></button><small>'+stock.code+'</small></td>' +
      '<td><b>'+number(stock.close)+'</b><small class="'+color(stock.pct)+'">'+pct(stock.pct)+'</small></td><td>'+name+'</td><td>'+m.days+' 天</td><td><b>'+m.score+'</b></td><td>'+badge(m.signal)+'</td>';
    tr.querySelector('b').textContent = stock.name;
    tr.onclick = () => show(stock, m);
    $('table').append(tr);
  }
  $('placeholder').hidden = !!visible.length;
  $('content').hidden = !visible.length;
  if (visible.length) {
    const stock = visible.find(s => s.code === selected?.code) || visible[0];
    show(stock, stock.matches[0]);
  }
}

// 展示选中模型的参考价及其对应的量价依据。
function show(stock, m) {
  selected = stock;
  match = m;
  document.querySelectorAll('tr[data-code]').forEach(tr => tr.classList.toggle('current',tr.dataset.code === stock.code));
  $('stock').innerHTML = '<h2></h2><small>'+stock.exchange.toUpperCase()+' '+stock.code+'</small><div class="spacer"></div><b>'+number(stock.close)+'</b><span class="'+color(stock.pct)+'">'+pct(stock.pct)+'</span>';
  $('stock').querySelector('h2').textContent = stock.name;
  $('matchTabs').replaceChildren();
  for (const item of stock.matches) {
    const btn = document.createElement('button');
    btn.textContent = item.name;
    btn.classList.toggle('active',m === item);
    btn.onclick = () => show(stock,item);
    $('matchTabs').append(btn);
  }
  const summary = document.createElement('span');
  summary.textContent = '调整 '+m.days+' 天　量比 '+m.shrink.toFixed(2)+'　止稳分 '+m.score;
  $('matchTabs').append(summary);
  $('levels').innerHTML = [['支撑价',m.support],['启动参考价',m.start],['突破参考价',m.breakout]]
    .map(([name,value]) => '<div>'+name+'<b>'+number(value)+'</b></div>').join('');
  $('explain').innerHTML = '<strong>入选依据</strong><p>'+m.detail+'</p>'+
    m.reasons.map(s => '<small>✓ '+s+'</small>').join('');
  drawChart();
}

// 日线使用选择日复权价格，成交量以股为单位。均线只从完整窗口开始绘制。
function drawChart(hover = -1) {
  if (!selected || $('content').hidden) return;
  const canvas = $('chart'), ctx = canvas.getContext('2d');
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  ctx.scale(ratio,ratio);
  ctx.font = '11px "Segoe UI","Microsoft YaHei"';
  const bars = selected.bars, step = (width-48)/bars.length;
  const x = i => (i+.5)*step;
  const top = Math.max(...bars.map(b => b[2]));
  const low = Math.min(...bars.map(b => b[3]));
  const range = top-low || 1;
  const y = v => 26+(top-v)/range*(height*.67-29);
  const base = height-23;
  const maxVolume = Math.max(...bars.map(b => b[5]));
  const candleWidth = Math.max(3,Math.floor(step*.59));
  function line(x1,y1,x2,y2,color) {
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(x1,y1);
    ctx.lineTo(x2,y2);
    ctx.stroke();
  }
  for (let i=0; i<=4; i++) {
    const value = low+range*i/4;
    line(0,y(value),width-43,y(value),'#e8edf3');
    ctx.fillStyle = '#7d8c9e';
    ctx.fillText(number(value),width-39,y(value)+4);
  }
  const index = bars.findIndex(b => b[0] === match.anchor);
  ctx.fillStyle = '#03846c0a';
  ctx.fillRect(x(index)-step/2,18,width-48-x(index)+step/2,base-18);
  line(0,height*.72,width-44,height*.72,'#e8edf3');
  bars.forEach(([day,o,h,l,c,v],i) => {
    const ink = c >= o ? '#e0525b' : '#00a283';
    line(x(i),y(h),x(i),y(l),ink);
    ctx.fillStyle = ink;
    ctx.fillRect(x(i)-candleWidth/2, Math.min(y(o),y(c)),candleWidth,Math.max(1.4,Math.abs(y(c)-y(o))));
    const vol = v/maxVolume*height*.16;
    ctx.globalAlpha = .7;
    ctx.fillRect(x(i)-candleWidth/2,base-vol,candleWidth,vol);
    ctx.globalAlpha = 1;
    const interval = width < 460 ? 8 : 6;
    if (i % interval === 0 && i < bars.length-3 || i === bars.length-1) {
      ctx.fillStyle = '#738498';
      ctx.fillText(dateLabel(day),Math.max(0,x(i)-13),height-5);
    }
  });
  ctx.fillStyle = '#718097';
  ctx.fillText('成交量',0,height*.72+14);
  $('ma').innerHTML = '<b>日 K · '+bars.length+' 日</b>';
  for (const [period,ink] of [[5,'#ce8825'],[10,'#5178da'],[20,'#9463c2']]) {
    let value;
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1.45;
    ctx.beginPath();
    for (let i=period-1;i<bars.length;i++) {
      value = bars.slice(i-period+1,i+1).reduce((s,b)=>s+b[4],0)/period;
      ctx.lineTo(x(i),y(value));
    }
    ctx.stroke();
    $('ma').innerHTML += '<span style="color:'+ink+'">MA'+period+' '+number(value)+'</span>';
  }
  const label = match.key === 'wick' ? '炸板' : '涨停';
  const tagX = Math.min(width-83,x(index)-17);
  ctx.fillStyle = '#233c55';
  ctx.beginPath();
  ctx.roundRect(tagX,0,34,19,4);
  ctx.fill();
  ctx.fillStyle = '#fff';
  ctx.fillText(label,tagX+6,13.5);
  ctx.setLineDash([3,3]);
  line(x(index),19,x(index),y(bars[index][2])-1,'#8b9baa');
  $('tooltip').hidden = hover < 0;
  if (hover >= 0) {
    const [day,o,h,l,c,v] = bars[hover];
    line(x(hover),20,x(hover),base,'#6e8599');
    $('tooltip').style.left = (x(hover)>width/2 ? 5 : width-155)+'px';
    $('tooltip').innerHTML = day+'<br>开 '+number(o)+'　高 '+number(h)+'<br>收 '+number(c)+'　低 '+number(l)+'<br>成交 '+(v/10000).toFixed(1)+' 万股';
  }
}

// 按当前筛选范围导出每个模型的日线依据，代码保留前导零。
function exportRows() {
  const entries = [['日期','代码','名称','形态','基准日','调整天数','收盘价','止稳分','信号','支撑价','启动价','突破价','入选依据']];
  for (const s of visible) {
    for (const m of s.matches) {
      entries.push([data.day,s.exchange.toUpperCase()+s.code,s.name,m.name,m.anchor,
        m.days,s.close,m.score,m.signal,m.support,m.start,m.breakout,m.detail]);
    }
  }
  const csv = entries.map(row=>row.map(s=>'"'+String(s).replaceAll('"','""')+'"').join(',')).join('\r\n');
  const url = URL.createObjectURL(new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8;'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = $('title').textContent+'_'+data.day+'.csv';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function dialog(title, paragraphs) {
  $('dialogTitle').textContent = title;
  $('dialogText').replaceChildren(...paragraphs.map(text=>{
    const p = document.createElement('p');
    p.textContent = text;
    return p;
  }));
  document.querySelector('dialog').showModal();
}

// 首次安装没有缓存，等用户手动更新后再按日期筛选。
async function initialize() {
  try {
    calendar = await api('calendar');
    $('date').replaceChildren(...calendar.days.map(day => new Option(day, day)));
    $('date').disabled = !calendar.days.length;
    if (!calendar.days.length) {
      $('older').disabled = $('newer').disabled = $('export').disabled = true;
      $('coverage').textContent = '暂无可筛选的行情';
      $('empty').textContent = '首次使用，请点击右上角“更新行情”下载最近 60 个交易日的日线。';
      drawModels();
      return;
    }
    await load();
  } catch (error) {
    $('empty').textContent = error.message;
    message('交易日历加载失败，请刷新页面');
  }
}

// 更新由用户手动发起，页面轮询同一批增量任务。
$('update').onclick = async () => {
  $('update').disabled = true;
  try {
    let state = await api('update','POST');
    while (state.running) {
      message(state.total ? '正在同步腾讯主板日线　'+state.done+' / '+state.total+'　未更新 '+state.failed+' 只'
        : '正在获取交易日期和沪深主板股票名单…');
      await new Promise(resolve=>setTimeout(resolve,1200));
      state = await api('update');
    }
    if (state.error) throw Error(state.error);
    message('已核对至 '+state.day+'，本次更新 '+(state.done-state.failed)+' 只，未更新 '+state.failed+' 只。');
    await initialize();
  } catch (error) {
    message('更新失败 · '+error.message);
  } finally {
    $('update').disabled = false;
  }
};
$('chart').onpointermove = e => {
  const i = Math.floor(e.offsetX/($('chart').clientWidth-48)*selected.bars.length);
  drawChart(i >= 0 && i < selected.bars.length ? i : -1);
};
$('chart').onpointerleave = () => drawChart();
new ResizeObserver(()=>drawChart()).observe($('plot'));
$('dismiss').onclick = () => document.querySelector('dialog').close();
$('guide').onclick = () => dialog('四种选股模型',[
  '仅扫描本地沪深主板 10cm 名单，按名录剔除 ST 和退市标记。窗口为最近 30 个交易日，至少有 25 根有效日 K。各形态独立判断，重叠时保留全部标签。',
  '首板缩量　前 5 日没有涨停，首板非一字。第 2～5 日逐日缩量，调整均量不超过首板的 70%，守住首板开盘价的 98%，回撤不超过 10%，低点企稳、振幅收窄。',
  '连板首阴　恰好二连板或三连板，次日首次断板收阴，跌幅不超过 6%，有下影或收盘承接。仅在首次断板日入选。',
  '炸板企稳　触及涨停未封住，上影占振幅至少 40%。后 1～3 日缩量至炸板日的 70% 以内，低点稳定且收在上半区。此模型可独立于前期连板触发。',
  'N 字回踩　前 10 根日 K 低点至涨停高点涨幅至少 15%，调整 3～8 日，回吐第一波的 25%～65%，均量缩至 70% 以内，MA10 不低于 MA20。',
  '止稳分　缩量、低点稳定各 20 分，振幅收窄、下影承接、收在上半区和支撑有效各 15 分。达到 70 分并守住支撑标记 B1，其余标记 W。日线量比为当日量除以基准日成交量。',
]);
$('missing').onclick = () => dialog('缺失行情',['所选日期缺行情或停牌的主板股票',data.missing.join('、')]);
$('export').onclick = exportRows;
$('date').onchange = load;
$('older').onclick = () => { $('date').selectedIndex++; load(); };
$('newer').onclick = () => { $('date').selectedIndex--; load(); };
$('search').oninput = render;
$('sort').onchange = render;
$('signal').onchange = render;
$('reset').onclick = () => { filter=''; drawModels(); render(); };
initialize();
