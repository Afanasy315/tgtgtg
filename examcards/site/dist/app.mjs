import {id,clean,norm,card,initial,validState,ready,learned,grade,shuffle,quizOptions,subject,dateKey,streak,count} from './core.mjs'
import {$,esc,sourceLink,icon,tile,label,subjCount,dayCount,dateLabel,btn,heading,modal,show,empty,notify,subjectFields,addButton,confirmAction,error} from './ui.mjs'
import {load,save,sync,api,config} from './storage.mjs'
import {addMaterial} from './import.mjs'

const app=$('#app')
let state,view='home',selected='',search='',filter='all',topic='',practice,layout=localStorage.getItem('mnemo-layout')||'grid'
const deckBy=id=>state.decks.find(d=>d.id===id)
const active=()=>deckBy(selected)
const quizCards=()=>state.decks.flatMap(d=>d.cards.map(c=>({d,c})))
const findCard=id=>quizCards().find(x=>x.c.id===id)
const dueList=()=>quizCards().filter(x=>ready(x.c))
const sections=[['home','house','Главная'],['library','layers','Карточки'],['stats','chart-no-axes-column','Статистика']]
const attr=(d,c)=>`data-deck="${d.id}" ${c?`data-card="${c.id}"`:''}`
const plusBtn=()=>btn('create','plus','','textbtn','Новый предмет')
function navbar(){
  $('header').innerHTML=`<div class="wrap navbar">
    <button class="brand" data-do="home"><img src="./logo.svg" alt="">Мнемо</button>
    <nav aria-label="Разделы">${sections.map(([page,ic,name])=>btn(page,ic,'',view===page?'navitem active':'navitem',name,view===page?'aria-current="page"':'')).join('')}</nav>
    <div class="account">
      ${btn('stats','','Серия занятий — '+dayCount(streak(state)),'series',`<svg aria-hidden="true" width="21" height="23" viewBox="0 0 24 26"><path fill="#ff852f" d="M12 1c1 7-6 7-5 13-1-1-2-3-2-5-7 9 0 16 7 16 8 0 15-9 5-19 0 2 0 3-1 4 0-4-1-7-4-9Z"/><path fill="#ffcc45" d="M12 13c1 4-6 6-3 10a5 5 0 0 0 8-4c0-2-2-5-5-6Z"/></svg>${streak(state)}`)}
      ${btn('settings','settings','Настройки','iconbtn settings')}
    </div></div>`
}
function navigation(page,deck=''){
  practice=null;view=page;selected=deck;search='';filter='all';topic=''
  if(modal.open)modal.close()
  render()
  window.scrollTo({top:0})
}
let writing=false
async function commit(){
  if(writing)return false
  writing=true
  try{await save(state);$('.save-error')?.remove();return true}
  catch(e){
    const alert=document.createElement('div')
    alert.className='save-error'
    alert.textContent='Изменения не сохранены. '+e.message
    alert.insertAdjacentHTML('beforeend',btn('export','download','','textbtn','Скачать копию'))
    $('.save-error')?.remove()
    document.body.prepend(alert)
    return false
  }finally{writing=false}
}
function deckCard(d){
  const total=d.cards.length, due=d.cards.filter(c=>ready(c)).length, done=d.cards.filter(learned).length
  const progress=total? Math.round(100*done/total):0
  return `<article class="subject ${d.kind}">
    <button class="subject-link" data-do="deck" ${attr(d)}>
    <span class="row">${tile(d.kind,30)}<span class="deck-spacer"></span></span>
    <span class="deck-copy"><strong>${esc(d.name)}</strong>
    <span class="meta">${label(total)}<i></i>${due} к повторению</span></span>
    <span class="deck-bottom"><span class="track"><span style="width:${progress}%"></span></span>
    <span class="progress-label">${progress}%</span></span>
    ${d.exam?`<span class="exam-date">${icon('calendar-days',16)} Экзамен ${dateLabel(d.exam)}</span>`:''}
    </button>
    ${btn('actions','ellipsis','Действия с предметом «'+d.name+'»','iconbtn dots','',attr(d))}
  </article>`
}
function home(){
  const due=dueList(), total=due.length, size=new Set(due.map(x=>x.d.id)).size, all=quizCards()
  const waiting=all.filter(x=>!x.c.a).length
  const upcoming=state.decks.filter(d=>d.exam&&d.exam>=dateKey()).sort((a,b)=>a.exam.localeCompare(b.exam))
  const complete=all.some(x=>x.c.a)
  const examples=state.decks.filter(d=>d.sample)
  return `<div class="row titlebar"><h1>Моя подготовка</h1>${addButton()}</div>
  <section class="hero">
    <div class="hero-copy">
      <span class="today">${icon('calendar-days',17)} План на сегодня</span>
      <h2>${total?`<b>${total}</b> ${label(total).split(' ')[1]} к&nbsp;повторению`:complete?'На сегодня всё!':'Начнём подготовку?'}</h2>
      <div class="details">${total?`<span>${icon('layers',19)}${subjCount(size)}</span><i></i><span>${icon('clock-3',18)}Около ${count(Math.ceil(total/2),'минуты','минут','минут')}</span>`:complete?'Все карточки повторены. Можно пройти квиз.':'Добавьте конспект или вопросы к экзамену.'}</div>
      <div class="buttons">
      ${total?btn('review','play','','primary start','Начать повторение'):complete?btn('allquiz','zap','','primary','Пройти квиз'):btn('add','plus','','primary','Добавить материал')}
      ${total?btn('allquiz','zap','','secondarybtn','Квиз'):''}
      </div>
    </div>
    <div class="hero-art"><img src="./mascot.png" alt=""></div>
  </section>
  ${waiting?btn('unanswered','circle-alert','','warning',label(waiting)+' без ответа. Дополнить') : ''}
  <div class="row section-title"><h2>Мои предметы</h2>
    <div class="tools">${plusBtn()}<div class="layout" aria-label="Вид предметов">${['grid','list'].map((v,i)=>btn(v,i?'list':'layout-grid',i?'Списком':'Сеткой',layout===v?'iconbtn on':'iconbtn','',`aria-pressed="${layout===v}"`)).join('')}</div></div>
  </div>
  ${state.decks.length?`<section class="decks ${layout}">${state.decks.map(deckCard).join('')}</section>`:empty('book-open','Здесь будут ваши предметы','Добавьте первый предмет, чтобы собрать в нём все темы и билеты.',plusBtn())}
  ${upcoming.length?`<div class="section-title"><h2>Ближайшие экзамены</h2></div><div class="panel">${upcoming.map(d=>`<button class="row exam-row" data-do="deck" ${attr(d)}>${tile(d.kind,21)}<strong>${esc(d.name)}</strong><span>${dateLabel(d.exam)}</span></button>`).join('')}</div>`:''}
  ${examples.length?`<div class="sample-note">${icon('info',17)}<span>Стартовые наборы можно заменить своими материалами.</span>${btn('remove-samples','','','textbtn','Убрать примеры')}</div>`:''}`
}
function library(){
  const d=active(), cards=d?d.cards:quizCards().map(x=>x.c)
  const topics=[...new Set(cards.map(c=>c.topic).filter(Boolean))]
  const options=[['all','Все'],['due','На сегодня'],['star','Избранное'],['draft','Без ответа']]
  return `${d?btn('library','layers','','textbtn back','Все карточки'):''}
    <div class="row titlebar"><h1>${d?tile(d.kind,23)+esc(d.name):'Карточки'}</h1>${addButton()}</div>
    <div class="toolbar">
      <div class="search">${icon('search')}<input type="search" aria-label="Поиск по карточкам" placeholder="Найти вопрос или ответ" value="${esc(search)}"></div>
      <select aria-label="Предмет" id="subject"><option value="">Все предметы</option>${state.decks.map(s=>`<option value="${s.id}" ${s===d?'selected':''}>${esc(s.name)}</option>`).join('')}</select>
      ${topics.length?`<select id="topic" aria-label="Тема"><option value="">Все темы</option>${topics.map(t=>`<option ${t===topic?'selected':''}>${esc(t)}</option>`).join('')}</select>`:''}
    </div>
    <div class="row filters"><div class="buttons">${options.map(([f,t])=>btn('filter','','',f===filter?'chip chosen':'chip',t,`data-filter="${f}"`)).join('')}</div>
    ${btn('manual','plus','','textbtn','Создать карточку')}</div>
    <div id="results"></div>`
}
function filtered() {
  const text=norm(search)
  return quizCards().filter(({d,c})=>(!selected||d.id===selected)&&(!topic||topic===c.topic)&&
    (!text||norm(c.q+' '+c.a+' '+c.topic+' '+c.source+' '+d.name).includes(text))&&
    (filter==='all'||filter==='due'&&ready(c)||filter==='star'&&c.star||filter==='draft'&&!c.a))
}
function results(){
  const list=filtered()
  const available=list.some(x=>x.c.a)
  $('#results').innerHTML=list.length?`<div class="row result-title"><h2>${label(list.length)}</h2>
    ${available?`<div class="buttons">${btn('cards','play','','primary small','Повторить')+btn('quiz','zap','','soft small','Квиз')}</div>`:''}</div>
    <div class="panel">${list.map(({d,c})=>`<div class="question">
      <button class="q-main" data-do="editCard" ${attr(d,c)}>
      <span class="q-tags"><b class="${d.kind}">${esc(d.name)}</b>${c.topic?esc(c.topic):''}</span>
      <strong>${esc(c.q)}</strong><span class="answer">${esc(c.a)||'Добавьте ответ, чтобы начать повторение'}</span>
      <span class="source">${esc(c.source)}${c.a&&c.due>Date.now()?' · '+new Date(c.due).toLocaleString('ru',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):''}</span>
      </button>
      ${btn('star','bookmark',c.star?'Убрать из избранного':'В избранное','iconbtn '+(c.star?'starred':''),'',attr(d,c))}
      ${btn('editCard','pen-line','Редактировать','iconbtn edit','','data-card="'+c.id+'"')}
      </div>`).join('')}</div>`:empty('search','Карточек нет',search||filter!=='all'?'Измените поиск или фильтры.':'Добавьте конспект или создайте карточку вручную.',btn('manual','plus','','soft','Создать карточку'))
}
function stats(){
  const all=quizCards(), total=state.history.reduce((n,h)=>n+h.total,0), ok=state.history.reduce((n,h)=>n+h.correct,0)
  const week=Array.from({length:7},(_,i)=>{let date=new Date();date.setDate(date.getDate()-6+i);return {date,n:state.history.find(h=>h.day===dateKey(date))?.total||0}})
  const max=Math.max(1,...week.map(e=>e.n))
  return `<div class="row titlebar"><h1>Статистика</h1>${btn('review','play','','primary','Повторить')}</div>
  <section class="metrics">${[['flame','Серия занятий',dayCount(streak(state))],['layers','Всего ответов',total],['target','Верных ответов',total?Math.round(100*ok/total)+'%':'—'],['circle-check','Выучено',all.filter(x=>learned(x.c)).length+' из '+all.length]].map(([ic,k,v])=>`<div class="panel">${icon(ic,24)}${k}<strong>${v}</strong></div>`).join('')}</section>
  <section class="panel chart"><h2>Ответы за неделю</h2>
    <div class="bars">${week.map(w=>`<div><b>${w.n}</b><span style="height:${Math.max(2,w.n/max*125)}px"></span>${w.date.toLocaleDateString('ru',{weekday:'short',day:'numeric'})}</div>`).join('')}</div>
    <p>${total?'Карточка считается выученной, когда интервал до повтора достигает трёх дней.':'После первого занятия здесь появятся ваши результаты.'}</p>
  </section>
  <div class="section-title"><h2>По предметам</h2></div>
  <section class="decks list">${state.decks.map(deckCard).join('')}</section>`
}
function render(){
  document.body.classList.toggle('training',!!practice)
  const back=window.Telegram?.WebApp?.BackButton
  if(back) (view!=='home'||practice)?back.show():back.hide()
  navbar()
  if(practice)return train()
  app.innerHTML=view==='home'?home():view==='library'?library():stats()
  if(view==='library')results()
}
function start(list,quiz=false) {
  const queue=shuffle(list.filter(x=>x.c.a))
  if(!queue.length){notify('Нет карточек для повторения.');return}
  practice={queue,quiz,index:0,correct:0,wrong:[],shown:false}
  render();window.scrollTo({top:0})
}
function train(){
  const {queue,index,quiz,shown,choice,correct,wrong}=practice
  if(index>=queue.length){
    app.innerHTML=`<section class="panel finish">${icon('trophy',56)}<h1>Занятие завершено!</h1><p>Получилось вспомнить ${correct} из ${queue.length}.</p>
      <p>${wrong.length?'Сложные карточки вернутся через 10 минут.':'Следующая тренировка по этим карточкам будет не раньше чем завтра.'}</p>
      <div class="buttons">${wrong.length?btn('again','rotate-ccw','','primary','Повторить ошибки'):''}${btn('exit','','','soft','Готово')}</div></section>`
    return
  }
  const {d,c}=queue[index]
  const multiple=quiz&&d.cards.some(v=>v.a&&norm(v.a)!==norm(c.a))
  if(multiple&&!practice.options)practice.options=quizOptions(c,d)
  app.innerHTML=`<section class="session">
  <div class="row">${btn('exit','x','Завершить занятие','iconbtn')}<strong>${quiz?'Квиз':'Повторение'} · ${index+1} из ${queue.length}</strong>${btn('star','bookmark',c.star?'Убрать из избранного':'В избранное','iconbtn '+(c.star?'starred':''),'',attr(d,c))}</div>
  <div class="track"><span style="width:${100*(index+(shown?1:0))/queue.length}%"></span></div>
  <div class="panel study-card">
    <div class="topic-label ${d.kind}">${icon('layers',17)}${esc(d.name)}${c.topic?' · '+esc(c.topic):''}</div>
    <h2>${esc(c.q)}</h2>
    ${multiple?`<div class="choices">${practice.options.map((v,i)=>btn('pick','','','choice '+(shown?v===c.a?'yes':choice===i?'no':'':''),`<span>${i+1}</span>${esc(v)}`,`data-i="${i}" ${shown?'disabled':''}`)).join('')}</div>`:''}
    ${shown?`<div class="solution">${multiple?practice.options[choice]===c.a?'Верно!':'Правильный ответ — '+esc(c.a):esc(c.a)}</div><div class="source">${sourceLink(c.source)}</div>`:''}
  </div>
  <div class="grade">
    ${shown?multiple?btn('next','','','primary',index===queue.length-1?'Результат':'Дальше'):['Не помню','Помню','Легко'].map((t,i)=>btn('grade','','','mark m'+i,t+`<small>${i?dayCount([1,3,7,14,30,60,120][Math.min(6,c.level+i-1)]):'10 минут'}</small>`,`data-i="${i}"`)).join(''):multiple?'':btn('reveal','eye','','primary','Показать ответ')}
  </div>
  ${quiz&&!multiple&&!shown?'<p>В этом предмете один вариант ответа. Проверьте себя самостоятельно.</p>':''}
  </section>`
}
async function next(mark){
  const p=practice,x=p.queue[p.index]
  if(p.busy)return
  p.busy=true
  grade(state,x.c,mark)
  if(mark)p.correct++;else p.wrong.push(x)
  p.index++;p.shown=false;p.options=null;p.choice=null
  await commit();p.busy=false
  if(practice===p)render()
}
function manageDeck(d){
  show(heading(esc(d.name))+`<div class="menu">${btn('deck','layers','','plain','Все карточки',attr(d))+btn('deckReview','play','','plain','Повторить предмет',attr(d))+btn('deckQuiz','zap','','plain','Пройти квиз',attr(d))+btn('add','plus','','plain','Добавить материал',attr(d))+btn('editDeck','pen-line','','plain','Изменить предмет',attr(d))+btn('deleteDeck','trash-2','','plain red','Удалить предмет',attr(d))}</div>`)
}
function editDeck(d){
  show(heading(d?'Изменить предмет':'Новый предмет')+`<form>${subjectFields(d)}<div class="error"></div><button class="primary">Сохранить</button></form>`)
  $('form',modal).onsubmit=async e=>{
    e.preventDefault()
    const {name,kind,exam}=Object.fromEntries(new FormData(e.target))
    if(!clean(name)||state.decks.some(s=>s!==d&&norm(s.name)===norm(name)))return error('Введите другое название предмета.')
    if(d)Object.assign(d,{name:clean(name),kind,exam,sample:false})
    else state.decks.unshift(subject(name,kind,exam))
    await commit();modal.close();render()
  }
}
function editCard(item){
  const {d,c}=item||{d:active()||state.decks[0]}
  show(heading(c?'Изменить карточку':'Новая карточка')+`<form>
    <label>Предмет<select name="deck">${state.decks.map(s=>`<option value="${s.id}" ${s===d?'selected':''}>${esc(s.name)}</option>`).join('')}<option value="new">Новый предмет</option></select></label>
    <input name="newName" placeholder="Название предмета" maxlength="80" ${d?'hidden':''}>
    <label>Тема<input name="topic" placeholder="Например, основы генетики" value="${esc(c?.topic||topic)}" maxlength="90"></label>
    <label>Вопрос<textarea rows="3" name="q" maxlength="4000" required>${esc(c?.q)}</textarea></label>
    <label>Ответ<textarea rows="3" name="a" maxlength="8000" placeholder="Можно заполнить позже">${esc(c?.a)}</textarea></label>
    ${c?.source?`<div class="source">${sourceLink(c.source)}</div>`:''}<div class="error"></div><div class="buttons"><button class="primary">Сохранить</button>${c?btn('deleteCard','trash-2','Удалить карточку','iconbtn red','',attr(d,c)):''}</div></form>`)
  const form=$('form',modal)
  form.deck.onchange=()=>form.newName.hidden=form.deck.value!=='new'
  form.onsubmit=async e=>{
    e.preventDefault()
    const {deck,newName,q,a,topic}=Object.fromEntries(new FormData(form))
    let dest=deckBy(deck)
    if(!clean(q))return error('Введите вопрос.')
    if(!dest){
      if(!clean(newName)||state.decks.some(s=>norm(s.name)===norm(newName)))return error('Укажите новое название предмета.')
      dest=subject(newName);state.decks.unshift(dest)
    }
    if(dest.cards.some(v=>v!==c&&norm(v.q)===norm(q)))return error('В этом предмете уже есть такой вопрос.')
    const row=c||card(q,a,'Своя карточка',topic)
    if(c) {
      if(c.q!==clean(q)||c.a!==clean(a))Object.assign(c,{due:0,level:0})
      Object.assign(c,{q:clean(q),a:clean(a),topic:clean(topic)})
      d.sample=false
      if(d!==dest)d.cards=d.cards.filter(v=>v!==c)
    }
    dest.sample=false
    if(!c||d!==dest)dest.cards.unshift(row)
    await commit()
    if(!c||d!==dest)navigation('library',dest.id)
    else {modal.close();render()}
  }
}

function settings(){
  show(heading('Настройки')+`<p>${config.synced?'Предметы и прогресс синхронизируются с вашим Telegram.':'Предметы и прогресс хранятся в этом браузере. Скачайте копию перед сменой устройства.'}</p>
  <div class="menu">${btn('export','download','','plain','Скачать резервную копию')}
  ${btn('restore','upload','','plain','Восстановить из файла')}<input type="file" id="backup" accept=".json" hidden>
  ${config.bot&&!config.tg?(config.synced?btn('logout','log-out','','plain','Отключить Telegram'):btn('pair','send','','plain','Подключить Telegram')):''}
  ${state.decks.some(d=>d.sample)?btn('remove-samples','trash-2','','plain red','Убрать примеры'):''}
  </div><p class="smalltext">Обработка на устройстве · PDF, сканы, фото, тексты, аудио${config.ai?'<br>На сервере подключён '+esc(config.ai):''}</p>`)
  $('#backup').onchange=async e=>{
    const f=e.target.files[0]
    if(!f)return
    try {
      if(f.size>5000000)throw Error()
      const parsed=JSON.parse(await f.text())
      if(!validState(parsed))throw Error()
      confirmAction('Восстановить копию?',subjCount(parsed.decks.length)+' из файла заменят текущие предметы и статистику.','Восстановить',async()=>{state=parsed;await commit();navigation('home')})
    }catch{notify('Не удалось прочитать копию Мнемо.')}
  }
}
async function action(b){
  const {do:task,deck,card:cid,i}=b.dataset, d=deckBy(deck), item=cid&&findCard(cid)
  if(practice?.busy||writing)return
  if(task==='close')return modal.close()
  if(task==='home'||task==='stats'||task==='library')return navigation(task)
  if(task==='deck')return navigation('library',deck)
  if(task==='grid'||task==='list'){layout=task;localStorage.setItem('mnemo-layout',task);return render()}
  if(task==='add')return addMaterial(state,d||active(),async dest=>{const ok=await commit();navigation('library',dest.id);return ok})
  if(task==='create'||task==='editDeck')return editDeck(d)
  if(task==='actions')return manageDeck(d)
  if(task==='manual'||task==='editCard')return editCard(item)
  if(task==='filter'){filter=b.dataset.filter;return render()}
  if(task==='unanswered'){navigation('library');filter='draft';return render()}
  if(task==='star'){
    item.c.star=!item.c.star;await commit();return render()
  }
  if(task==='deleteDeck')return confirmAction('Удалить предмет?',`«${d.name}» и все его карточки будут удалены.`,'Удалить',async()=>{
    state.decks=state.decks.filter(s=>s!==d);await commit();navigation('home')
  })
  if(task==='deleteCard')return confirmAction('Удалить карточку?',item.c.q,'Удалить',async()=>{
    d.cards=d.cards.filter(c=>c!==item.c);await commit();render()
  })
  if(task==='remove-samples')return confirmAction('Убрать примеры?','Будут удалены только стартовые наборы, в которые вы не добавляли свои карточки.','Убрать',async()=>{
    state.decks=state.decks.filter(s=>!s.sample);await commit();navigation('home')
  })
  if(task==='settings')return settings()
  if(task==='export'){
    const a=document.createElement('a')
    a.href=URL.createObjectURL(new Blob([JSON.stringify(state)],{type:'application/json'}))
    a.download='Мнемо-'+dateKey()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000)
  }
  if(task==='restore')return $('#backup').click()
  if(task==='pair'){
    show(heading('Подключить Telegram')+`<p>Отправьте боту /link и введите одноразовый код. Откроются карточки из бота. Локальные наборы останутся в браузере отдельно.</p>
    <form><label>Код<input name="code" required maxlength="20" autocomplete="one-time-code"></label><div class="error"></div><button class="primary">Подключить</button></form>`)
    $('form',modal).onsubmit=async e=>{
      e.preventDefault()
      try{const r=await api('pair',{code:e.target.code.value.trim()});localStorage.setItem('mnemo-token',r.token);location.reload()}
      catch(err){error(err.message)}
    }
  }
  if(task==='logout'){await api('logout',{});localStorage.removeItem('mnemo-token');location.reload()}
  if(task==='review')return start(dueList())
  if(task==='allquiz')return start(quizCards(),true)
  if(task==='cards'||task==='quiz')return start(filtered(),task==='quiz')
  if(task==='deckReview'||task==='deckQuiz'){modal.close();return start(d.cards.map(c=>({d,c})),task==='deckQuiz')}
  if(task==='exit'){practice=null;return render()}
  if(task==='again')return start(practice.wrong,practice.quiz)
  if(task==='reveal'||task==='pick'){practice.shown=true;practice.choice=Number(i);return train()}
  if(task==='next')return next(Number(practice.options[practice.choice]===practice.queue[practice.index].c.a))
  if(task==='grade')return next(Number(i))
}
document.addEventListener('click',e=>{
  const b=e.target.closest('[data-do]')
  if(b)action(b).catch(err=>notify(err.message))
  if(e.target===modal&&e.clientX>=0&&!modal.matches(':hover'))modal.close()
})
document.addEventListener('input',e=>{if(e.target.matches('.search input')){search=e.target.value;results()}})
document.addEventListener('change',e=>{
  if(e.target.id==='subject')navigation('library',e.target.value)
  if(e.target.id==='topic'){topic=e.target.value;results()}
})
document.addEventListener('keydown',e=>{
  if(!practice||modal.open||e.repeat||e.altKey||e.metaKey||e.ctrlKey)return
  if(e.key==='Escape')return action($('[data-do="exit"]'))
  if(e.code==='Space'){e.preventDefault();$('[data-do="reveal"],[data-do="next"]')?.click()}
  if(/^[1-4]$/.test(e.key))$(`.session [data-i="${Number(e.key)-1}"]`)?.click()
})
try {
  state=await load()
  if(!validState(state))throw Error('Проверьте сохранённые данные.')
  render()
  const tg=window.Telegram?.WebApp
  tg?.ready();tg?.expand()
  if(tg)tg.BackButton.onClick(()=>{if(modal.open)modal.close();else if(practice){practice=null;render()}else navigation('home')})
  const refresh=async()=>{
    if(writing||document.hidden||practice||modal.open||$('.search input')===document.activeElement)return
    try{
      const fresh=await sync()
      if(fresh){state=fresh;if(selected&&!active())selected=''}
      if((fresh||view==='home')&&!practice&&!modal.open)render()
    }catch(err){notify(err.message)}
  }
  document.addEventListener('visibilitychange',refresh)
  setInterval(refresh,60000)
}catch(e){
  app.innerHTML=empty('circle-alert','Не удалось открыть карточки',e.message,btn('retry','refresh-cw','','soft','Попробовать снова'))
  $('[data-do="retry"]').onclick=()=>{if(!config.tg)localStorage.removeItem('mnemo-token');location.reload()}
}
