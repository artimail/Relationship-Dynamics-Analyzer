'use strict';
let quoteFilters={page:1,q:'',status:'all'},quotePreview=null,researchConfirmedHash=null;
function researchRemaining(d){return {pages:Object.entries(d.preview_pages).reduce((n,[s,v])=>n+Math.max(0,v-d.reviewed_pages[s]),0),quotes:d.quote_review?.unreviewed || 0};}
function researchGate(){
    if(!researchDraft || !$('#rx-confirm'))return;
    const r=researchRemaining(researchDraft),ready=!r.pages && !r.quotes;
    if(researchConfirmedHash!==researchDraft.sha256)$('#rx-confirm').checked=false;
    $('#rx-confirm').disabled=!ready;
    $('#rx-release').disabled=!ready || !$('#rx-confirm').checked;
    $('#rx-blockers').textContent=ready?'Все обязательные материалы проверены. Подтвердите формирование архива.':`Осталось проверить: страниц — ${r.pages}, цитат — ${r.quotes}. Откройте нужный раздел ниже. Галочка доступна после проверки.`;
}
researchReviewPanel=function(){
    const d=researchDraft;if(!d || !$('#rx-review'))return;
    if(researchConfirmedHash!==d.sha256)researchConfirmedHash=null;
    const q=d.quote_review || {reviewed:0,total:0};
    $('#rx-review').innerHTML=`<section class="panel research-review"><h2>Проверка исследовательского пакета</h2><p>${esc(d.warning)}</p><p>${fmt(d.manifest.counts.claims)} выводов · ${fmt(d.estimated_uncompressed_bytes)} байт · цитаты проверены: <strong id="rx-quote-count">${q.reviewed} из ${q.total}</strong></p><div id="rx-blockers" class="banner" role="status"></div><div class="button-row">${Object.entries(d.preview_pages).map(([s,n])=>`<button class="secondary" data-rx-section="${s}">${{summary:'Обзор и ограничения',claims:'Наблюдения и гипотезы',evidence:'Все свидетельства'}[s]} (${d.reviewed_pages[s]}/${n})</button>`).join('')}<button class="primary" id="rx-quotes-open">Проверка цитат</button></div><div id="rx-preview"></div><label class="check-label"><input id="rx-confirm" type="checkbox" ${researchConfirmedHash===d.sha256?'checked':''}>Я проверил все материалы и риск идентификации; подтверждаю формирование этого локального архива.</label><button class="primary" id="rx-release" disabled>Создать архив</button>${d.released?`<p><a class="secondary" id="rx-download" href="/api/research/${d.draft_id}/download" download>Скачать ZIP</a></p>`:''}<p class="tiny muted">Ничего не отправляется. Изменение содержимого требует нового подтверждения.</p></section>`;
    researchGate();
};
const researchLabels={statement:'Наблюдение / гипотеза',rationale:'Основания',alternatives:'Альтернативные объяснения',limitations:'Ограничения',unknowns:'Неизвестные обстоятельства',narrative:'Аналитический текст',observations:'Наблюдения',hypotheses:'Гипотезы',support:'Поддержка',confidence:'Уверенность',low:'Низкая',moderate:'Умеренная',high:'Высокая'};
function researchHuman(v){
    if(v==null)return '<span class="muted">Нет сведений</span>';
    if(Array.isArray(v))return `<ul>${v.map(x=>`<li>${researchHuman(x)}</li>`).join('')}</ul>`;
    if(typeof v==='object')return `<dl>${Object.entries(v).map(([k,x])=>`<dt>${esc(researchLabels[k] || k.replaceAll('_',' '))}</dt><dd>${researchHuman(x)}</dd>`).join('')}</dl>`;
    return esc(String(v));
}
function quoteCard(item){return `<article class="observation quote-card"><h3>Цитата ${item.number || ''} · ${esc(deliveryLabel(item))}</h3><p class="small muted">Контекст до:</p>${(item.before || []).map(m=>`<p class="quote-text">${esc(deliveryLabel(m))}: ${esc(m.text)}</p>`).join('') || '<p class="muted">Нет доступного контекста</p>'}<blockquote>${esc(item.text || 'Без дословного текста')}</blockquote><p class="small muted">Контекст после:</p>${(item.after || []).map(m=>`<p class="quote-text">${esc(deliveryLabel(m))}: ${esc(m.text)}</p>`).join('') || '<p class="muted">Нет доступного контекста</p>'}<p class="small">Связанные выводы: ${(item.related_claims || []).map(c=>esc(c.id)).join(', ') || 'Не указаны'}</p>${(item.interpretations || []).map(x=>`<p class="small"><strong>${x.kind==='hypothesis'?'Гипотеза':'Наблюдение'}: ${esc(x.statement || x.claim_id)}</strong><br>Уверенность: ${esc(researchLabels[x.confidence] || x.confidence)}. Альтернативы: ${esc((x.alternatives || []).join('; '))}</p>`).join('')}<div class="button-row">${item.legacy?`<button class="secondary" data-rx-exclude="${esc(item.id)}">Исключить фрагмент</button>`:!item.excluded?`<button class="primary" data-quote-review="${esc(item.id)}" data-digest="${esc(item.review_digest)}" ${item.reviewed?'disabled':''}>${item.reviewed?'✓ Проверено':'Подтвердить цитату'}</button><button class="secondary" data-quote-exclude="${esc(item.id)}">Исключить цитату</button>`:'<span class="badge">Исключено из ZIP</span>'}<button class="secondary" data-rx-source="${esc(item.id)}">Открыть локальный источник</button></div></article>`;}
async function researchQuotes(){
    quotePreview=await api(`/api/research/${researchDraft.draft_id}/quotes?page=${quoteFilters.page}&q=${encodeURIComponent(quoteFilters.q)}&status=${quoteFilters.status}`);
    quoteFilters.page=quotePreview.page;
    $('#rx-preview').innerHTML=`<div class="subtle-box"><h3>Проверка цитат — страница ${quotePreview.page} из ${quotePreview.pages}</h3><p>Показаны реальные фрагменты будущего ZIP вместе с контекстом. Исключённые фрагменты доступны только в соответствующем фильтре.</p><div class="button-row"><input id="quote-search" aria-label="Поиск по цитатам" maxlength="200" value="${esc(quoteFilters.q)}" placeholder="Найти текст цитаты"><select id="quote-status" aria-label="Статус цитат">${[['all','Все цитаты'],['unreviewed','Не проверено'],['reviewed','Проверено'],['excluded','Исключено']].map(([v,l])=>`<option value="${v}" ${v===quoteFilters.status?'selected':''}>${l}</option>`).join('')}</select><button class="secondary" id="quote-search-button">Найти</button></div>${quotePreview.data.map(quoteCard).join('') || '<p>В этой выборке цитат нет.</p>'}<div class="button-row"><button class="secondary" data-quote-page="${quotePreview.page-1}" ${quotePreview.page<=1?'disabled':''}>← Назад</button><span>${quotePreview.page} / ${quotePreview.pages}</span><button class="secondary" data-quote-page="${quotePreview.page+1}" ${quotePreview.page>=quotePreview.pages?'disabled':''}>Далее →</button></div></div>`;
}
researchShow=async function(section,page=1){
    researchPreview=await api(`/api/research/${researchDraft.draft_id}/preview?section=${section}&page=${page}`);
    const p=researchPreview;
    const content=Array.isArray(p.data)?p.data.map(item=>item.text!==undefined?quoteCard({...item,legacy:true}):`<article class="observation"><h3>${esc(item.statement || item.id)}</h3>${researchHuman(item)}<div class="button-row"><button class="secondary" data-rx-source="${esc(item.id)}">Открыть локальный источник</button><button class="secondary" data-rx-exclude="${esc(item.id)}">Исключить фрагмент</button></div></article>`).join(''):researchHuman(p.data);
    $('#rx-preview').innerHTML=`<div class="subtle-box"><h3>${esc(section)} — страница ${p.page} из ${p.pages}</h3>${content || '<p>Нет материалов</p>'}<div class="button-row"><button class="secondary" data-rx-prev ${p.page<=1?'disabled':''}>← Назад</button><button class="secondary" id="rx-mark">Эта страница проверена</button><button class="secondary" data-rx-next ${p.page>=p.pages?'disabled':''}>Далее →</button></div></div>`;
};
document.addEventListener('change',async e=>{try{
    if(e.target.id==='rx-confirm'){researchConfirmedHash=e.target.checked?researchDraft.sha256:null;researchGate();}
    if(e.target.id==='quote-status'){quoteFilters.status=e.target.value;quoteFilters.q=$('#quote-search').value;quoteFilters.page=1;await researchQuotes();}
}catch(error){fail(error);}});
document.addEventListener('keydown',e=>{if(e.target.id==='quote-search' && e.key==='Enter')$('#quote-search-button').click();});
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b || b.disabled)return;try{
    if(b.id==='rx-quotes-open'){quoteFilters.page=1;await researchQuotes();}
    if(b.id==='quote-search-button'){quoteFilters.q=$('#quote-search').value;quoteFilters.page=1;await researchQuotes();}
    if(b.dataset.quotePage){quoteFilters.page=Number(b.dataset.quotePage);await researchQuotes();}
    if(b.dataset.quoteReview){b.disabled=true;researchDraft=await api(`/api/research/${researchDraft.draft_id}/quotes/${b.dataset.quoteReview}/review`,{digest:b.dataset.digest});researchReviewPanel();await researchQuotes();}
    if(b.dataset.quoteExclude){researchConfirmedHash=null;researchDraft=await api(`/api/research/${researchDraft.draft_id}/exclude`,{evidence_id:b.dataset.quoteExclude});researchReviewPanel();await researchQuotes();toast('Фрагмент исключён. Подтверждения неизменённых цитат сохранены.');}
    if(b.id==='retry-language'){await api('/api/analysis/retry-language',{});toast('Языковые задания возвращены в очередь. Нажмите «Возобновить».');await refresh();}
}catch(error){researchConfirmedHash=null;researchGate();fail(error);}});
Object.assign(reasons,{language_jobs_need_review:'Независимые задания завершены; языковые ошибки требуют проверки'});

window.addEventListener('DOMContentLoaded',()=>Object.assign(errors,{analysis_language_mismatch:'После трёх попыток язык ответа не подтверждён. Независимые задания продолжаются; для новой попытки используйте «Повторить языковые задания».',language_jobs_need_review:'Независимые задания обработаны. Есть языковые ошибки; зависимые сводки заблокированы.'}));
