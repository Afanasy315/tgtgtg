import {card,clean,extract,subject,norm,addCards} from './core.mjs'
import {$,esc,sourceLink,icon,btn,modal,show,heading,error,label,notify} from './ui.mjs'
import {api,config} from './storage.mjs'
import {accepted,sound,extension,readFiles} from './files.mjs'

export function addMaterial(state,existing,finish){
  let files=[],busy=false
  show(heading('Добавить материал')+`<form id="import-form">
    <label>Предмет<input name="subject" list="decks" placeholder="Выберите или введите новый" maxlength="80" required autocomplete="off" value="${esc(existing?.name)}"></label>
    <datalist id="decks">${state.decks.map(d=>`<option value="${esc(d.name)}"></option>`).join('')}</datalist>
    <label class="drop" tabindex="0">${icon('cloud-upload',32)}<strong>Выберите файлы или перетащите сюда</strong><span>PDF, DOCX, PPTX, фото, текст или запись лекции</span>
    <input type="file" multiple id="upload" accept="${[...accepted,...sound].map(ext=>'.'+ext).join(',')}" hidden></label>
    <div class="file-list"></div>
    <div class="transcripts" hidden></div>
    <label>Конспект или тема<textarea rows="3" name="notes" maxlength="100000" placeholder="Вставьте текст, например&#10;Митоз — деление клетки на две дочерние"></textarea></label>
    <details><summary>${icon('list-checks')}Вопросы к экзамену</summary>
      <textarea aria-label="Вопросы к экзамену" name="questions" rows="3" maxlength="10000" placeholder="Один вопрос на строку. Подберём ответы из конспекта."></textarea>
    </details>
    <label>Как создать карточки<select name="mode">
      <option value="local">По материалам · без ключа</option>
      <option value="semantic">Подобрать ответы к билетам · ИИ на устройстве</option>
      <option value="wiki">Найти по теме · Википедия</option>
      ${config.ai?`<option value="ai">${esc(config.ai)} · по материалам или теме</option>`:''}
      ${config.ai==='Gemini'?'<option value="web">Gemini + поиск Google · по теме</option>':''}
    </select></label>
    <div class="note"></div>
    <div class="error" role="alert"></div>
    <button class="primary submit">${icon('sparkles')}Создать карточки</button>
    </form>`,true)
  const form=$('#import-form'), drop=$('.drop'), list=$('.file-list'), input=$('#upload'), mode=form.mode
  const transcripts=new Map()
  const transcriptBox=$('.transcripts',form)
  const controller=new AbortController()
  const cancel=()=>controller.abort()
  modal.addEventListener('close',cancel,{once:true})
  function hint(){
    const hasAudio=files.some(f=>sound.includes(extension(f.name)))
    $('.note',form).textContent=({
      local:'Определения и факты превратятся в вопросы и задания с пропусками. Ответы можно исправить перед сохранением.',
      semantic:'Добавьте конспект и вопросы к экзамену. Модель E5 найдёт фрагменты по смыслу. При первом запуске загрузится около 120 МБ с Hugging Face. Сверьте ответы.',
      wiki:'Введите до 10 тем по одной на строку. Текст запроса получит русская Википедия. В карточках будут фрагменты из начала статей и ссылка на источник.',
      ai:config.ai==='Gemini'?'Текст и файлы для анализа будут переданы Google Gemini. Проверьте ответы модели.':'Текст обработает модель Ollama на вашем сервере. Проверьте ответы.',
      web:'Тема или вопросы будут отправлены в Gemini для поиска в Google. Используйте только общедоступные данные.'
    })[mode.value]+(hasAudio&&!(mode.value==='ai'&&config.ai==='Gemini')?' Для аудио загрузится Whisper с Hugging Face. Расшифровка идёт на устройстве.':'')
  }
  function update(){
    for(const [file,area] of transcripts)if(!files.includes(file)){area.parentElement.remove();transcripts.delete(file)}
    transcriptBox.hidden=!transcripts.size
    list.innerHTML=files.map((f,i)=>`<div class="file">${icon('file-text',18)}<span>${esc(f.name)}</span>${btn('unfile','x','Убрать файл','iconbtn','',`data-index="${i}"`)}</div>`).join('')
    hint()
  }
  function take(batch){
    if(busy)return
    for(const f of batch){
      if(![...accepted,...sound].includes(extension(f.name)))return error('Этот формат не поддерживается. Попробуйте экспорт в PDF, DOCX или TXT.')
      if(f.size>100*1024*1024)return error('Файл больше 100 МБ. Разделите его на части.')
      if(!files.some(x=>x.name===f.name&&x.size===f.size))files.push(f)
      update()
    }
    error('')
  }
  mode.onchange=hint;hint()
  input.onchange=()=>{take(input.files);input.value=''}
  list.onclick=e=>{const b=e.target.closest('button');if(b&&!busy){files.splice(Number(b.dataset.index),1);update()}}
  drop.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();input.click()}}
  drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')}
  drop.ondragleave=()=>drop.classList.remove('over')
  drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');take(e.dataTransfer.files)}
  const submit=$('.submit',form)
  const status=s=>{if(!controller.signal.aborted)submit.textContent=s}
  form.onsubmit=async e=>{
    e.preventDefault()
    if(busy)return
    const name=clean(form.subject.value), text=form.notes.value.trim(), questions=form.questions.value.trim(), method=mode.value
    if(!name)return error('Укажите название предмета.')
    if(!files.length&&!text&&!questions)return error('Добавьте файл, конспект, тему или вопросы.')
    if(['web','wiki'].includes(method)&&files.length)return error('Для поиска используйте только текст темы или вопросов. Файлы можно разобрать в режиме «По материалам».')
    busy=true;error('');form.inert=true;form.setAttribute('aria-busy','true')
    submit.scrollIntoView({block:'nearest'})
    status('Готовлю карточки…')
    try{
      let docs=[]
      if(questions)docs.push({name:'Вопросы к экзамену',program:true,text:questions})
      if(text)docs.push({name:'Конспект',text})
      const cloud=method==='ai'&&config.ai==='Gemini'
      const upload=cloud?files.filter(f=>['pdf','jpeg','jpg','webp','png',...sound].includes(extension(f.name))):[]
      if(upload.reduce((sum,f)=>sum+f.size,0)>14*1024*1024)throw Error('Для Gemini загрузите до 14 МБ файлов за раз или выберите обработку на устройстве.')
      const audio=cloud?[]:files.filter(f=>sound.includes(extension(f.name)))
      let changed=false
      for(const f of audio){
        if(!transcripts.has(f)){
          const {transcribe}=await import('./models.mjs')
          const result=await transcribe(f,status)
          controller.signal.throwIfAborted()
          const label=document.createElement('label'),area=document.createElement('textarea')
          label.textContent='Проверьте расшифровку · '+f.name
          area.value=result;area.rows=7;area.maxLength=500000
          label.append(area);transcriptBox.append(label)
          transcriptBox.hidden=false;transcripts.set(f,area);changed=true
        }
        docs.push({name:f.name,text:transcripts.get(f).value})
      }
      if(changed){
        transcriptBox.scrollIntoView({block:'center'})
        return
      }
      docs.push(...await readFiles(files.filter(f=>!upload.includes(f)&&!audio.includes(f)),status))
      const deck=state.decks.find(d=>norm(d.name)===norm(name))||subject(name)
      let cards
      status('Составляю вопросы…')
      if(method==='local'){
        cards=extract(docs,deck.cards)
      }else if(method==='semantic'){
        cards=await (await import('./models.mjs')).matchQuestions(docs,deck.cards,status)
      }else if(method==='wiki'){
        cards=await (await import('./wiki.mjs')).lookup([text,questions].filter(Boolean).join('\n'),status,controller.signal)
      }else{
        const files=await Promise.all(upload.map(f=>new Promise((resolve,reject)=>{
          const r=new FileReader()
          r.onload=()=>resolve({name:f.name,data:r.result.split(',')[1]})
          r.onerror=reject;r.readAsDataURL(f)
        })))
        const res=await api('generate',{name,docs,files,search:method==='web'},controller.signal)
        cards=res.cards.map(c=>card(c.q,c.a,c.source,c.topic))
      }
      controller.signal.throwIfAborted()
      const old=new Map(deck.cards.map(c=>[norm(c.q),c]))
      cards=cards.filter(c=>!old.has(norm(c.q))||(!old.get(norm(c.q)).a&&c.a))
      if(!cards.length)throw Error('Не нашлось новых вопросов. Попробуйте добавить текст с определениями или вопросами.')
      if(cards.length>400||cards.some(c=>c.q.length>4000||c.a.length>8000))throw Error('Материал слишком объёмный. Разделите его на части до 400 карточек.')
      preview(cards,deck,state,finish,method)
    }catch(err){
      if(!controller.signal.aborted)error(err.message||'Не удалось обработать материал.')
    }finally{
      busy=false;form.inert=false;form.removeAttribute('aria-busy');submit.innerHTML=icon('sparkles')+(transcripts.size?'Продолжить с расшифровкой':'Создать карточки')
    }
  }
}
function preview(cards,deck,state,finish,method){
  const prev=$('#import-form')
  show(heading('Проверить карточки')+`<p>${esc(deck.name)} · ${label(cards.length)}. ${method==='local'?'Проверьте формулировки и совпадения с конспектом.':'Сверьте ответы с источниками.'} Пустые ответы сохранятся отдельно и не попадут в тренировку.</p>
    <form class="preview"><div class="drafts">${cards.map((c,i)=>`<div class="draft" data-index="${i}">
       <div class="row"><span class="source">${icon('file-text',16)}${sourceLink(c.source)}</span>${btn('omit','x','Исключить карточку','iconbtn')}</div>
       <label>Тема<input name="topic" maxlength="90" value="${esc(c.topic)}" placeholder="Например, билет 1"></label>
       <label>Вопрос<textarea rows="2" name="q" maxlength="4000" required>${esc(c.q)}</textarea></label>
       <label>Ответ<textarea rows="2" name="a" placeholder="Нет ответа в материалах" maxlength="8000">${esc(c.a)}</textarea></label>
    </div>`).join('')}</div>
    <div class="error" role="alert"></div><div class="buttons sticky">${btn('return','','','soft','Назад')}<button class="primary">Сохранить</button></div></form>`,true)
  const form=$('form',modal)
  form.onclick=e=>{
    const b=e.target.closest('button')
    if(b?.dataset.do==='omit')b.closest('.draft').remove()
    if(b?.dataset.do==='return'){
      show(heading('Добавить материал'),true);modal.append(prev)
    }
  }
  form.onsubmit=async e=>{
    e.preventDefault()
    const fresh=Array.from(form.querySelectorAll('.draft'),el=>card($('[name=q]',el).value,$('[name=a]',el).value,cards[el.dataset.index].source,$('[name=topic]',el).value))
    if(!fresh.length||fresh.some(c=>!c.q))return error('Оставьте хотя бы одну карточку с вопросом.')
    const n=addCards(deck,fresh)
    if(!n)return error('Такие карточки уже есть в предмете.')
    if(!state.decks.includes(deck))state.decks.unshift(deck)
    deck.sample=false
    if(await finish(deck))notify('Сохранено · '+label(n))
  }
}
