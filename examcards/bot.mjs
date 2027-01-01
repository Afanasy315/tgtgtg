import {setTimeout as pause} from 'node:timers/promises'
import {norm,subject,ready,grade,extract,addCards,shuffle,quizOptions} from './site/dist/core.mjs'
import {extension,pictures,sound} from './site/dist/files.mjs'
import {generate,Problem,provider} from './ai.mjs'
import {lookup} from './site/dist/wiki.mjs'
import {documents} from './documents.mjs'

function attachment(m){
  if(m.document)return [m.document,m.document.file_name||'Файл']
  if(m.photo?.length)return [m.photo.at(-1),'Фото.jpg']
  if(m.voice)return [m.voice,'Голосовое.ogg']
  if(m.audio)return [m.audio,m.audio.file_name||'Запись.mp3']
  if(m.video)return [m.video,m.video.file_name||'Лекция.mp4']
  return []
}
const inline=rows=>({reply_markup:{inline_keyboard:rows}})
const button=(text,callback_data)=>({text,callback_data})
const limit=20*1024*1024

export function telegram(token){
  const root='https://api.telegram.org/'
  async function call(method,data){
    const r=await fetch(root+'bot'+token+'/'+method,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),signal:AbortSignal.timeout(55000)})
    const json=await r.json()
    if(!json.ok)throw new Problem('Ошибка Telegram '+r.status+'. Проверьте токен и доступ бота.')
    return json.result
  }
  async function download(file){
    if(file.file_size>limit)throw new Problem('Через бота можно прислать до 20 МБ. Загрузите файл в приложении.')
    const info=await call('getFile',{file_id:file.file_id})
    const response=await fetch(root+'file/bot'+token+'/'+info.file_path,{signal:AbortSignal.timeout(90000)})
    if(!response.ok)throw new Problem('Не удалось загрузить файл из Telegram.')
    const data=Buffer.from(await response.arrayBuffer())
    if(data.length>limit)throw new Problem('Файл больше 20 МБ.')
    return data
  }
  return {call,download}
}
export function handler(store,allowed,env,client){
  const url=env.MNEMO_URL
  const open=url?[[{text:'Открыть Мнемо',web_app:{url}}]]:[]
  const home=inline([...open,[button('Повторить','review'),button('Квиз','quiz')],[button('Предметы','decks')]])
  const prompt=`Мнемо · подготовка к экзаменам

/subject Биология — создать или выбрать предмет
/decks — список предметов
/topic и тема — искать в Википедии
/review — повторить карточки
/quiz — проверить себя
/link — подключить браузер
/id — мой номер

Пришлите текст, PDF, Word, презентацию, фото или запись. Можно отправить несколько файлов подряд. Без команды материалы обрабатываются локально. В приложении удобно проверять и править ответы.${provider(env)?'\n\n/ai и тема или подпись /ai к файлу — отправить в '+provider(env)+'.':''}${provider(env)==='Gemini'?'\n/search и вопрос — отправить тему в Google для поиска.':''}`
  const sessions=new Map()
  async function handle(update){
    const cb=update.callback_query, m=cb?.message||update.message
    if(m?.chat?.type!=='private')return
    const user=String(m.chat.id)
    if(String((cb||m).from?.id)!==user)return
    const send=(text,extra=home)=>client.call('sendMessage',{chat_id:user,text,link_preview_options:{is_disabled:true},...extra})
    const text=(m.text||m.caption||'').trim()
    if(!cb&&text==='/id')return send('Ваш ID — '+user,{})
    if(!allowed.has(user))return send('Это личный бот. Ваш ID — '+user+'. Владелец может добавить его в MNEMO_USERS.',{})
    if(cb)await client.call('answerCallbackQuery',{callback_query_id:cb.id})
    const cmd=cb?cb.data:text.split(/\s+/)[0].split('@')[0].replace(/^\//,'')
    const arg=text.replace(/^\/\S+\s*/,'').trim()
    const record=store.read(user)
    let active=record.state.decks.find(d=>d.id===record.current)||record.state.decks[0]
    if(!cb&&/^\/(start|help)(@\w+)?(\s|$)/.test(text))return send(prompt)
    if(!cb&&cmd==='link'&&text.startsWith('/')){
      const code=store.issue(user,'pair')
      return send('Код для подключения сайта на 5 минут\n\n'+code+'\n\nВведите его в настройках Мнемо на своём сервере. Никому не пересылайте код.',{})
    }
    if((cb||text.startsWith('/'))&&cmd==='decks'){
      const rows=record.state.decks.slice(0,90).map(d=>[button(d.name+' · '+d.cards.length,'select:'+d.id)])
      return rows.length?send('Выберите предмет для следующих файлов.',inline([...rows,...open])):send('Создайте предмет командой /subject Биология')
    }
    if((!cb&&text.startsWith('/')&&cmd==='subject')||(cb&&cmd.startsWith('select:'))){
      const byId=cb&&cmd.slice(7)
      if(!cb&&(!arg||arg.length>80))return send('Напишите /subject и название до 80 символов.')
      let deck=record.state.decks.find(d=>byId?d.id===byId:norm(d.name)===norm(arg))
      if(!deck){
        if(cb)return send('Этот предмет уже удалён.')
        deck=subject(arg);record.state.decks.unshift(deck);store.write(user,record)
      }
      store.select(user,deck.id)
      return send('Выбран предмет «'+deck.name+'». Пришлите конспект, файл или список вопросов.')
    }
    async function ask(quiz){
      const due=record.state.decks.flatMap(d=>d.cards.filter(c=>ready(c)).map(c=>({c,d})))
      if(!due.length)return send('Пока нет карточек к повторению. Добавьте материалы или проверьте вопросы без ответа в приложении.')
      const {c,d}=shuffle(due)[0]
      const options=quiz?quizOptions(c,d):[]
      const multiple=options.length>=2
      const rows=multiple?options.map((v,i)=>[button(String(i+1),'pick:'+i)]):[[button('Показать ответ','show')]]
      const choices=multiple?'\n\n'+options.map((v,i)=>(i+1)+'. '+v.slice(0,400)).join('\n'):''
      const post=await send(d.name+'\n\n'+c.q.slice(0,2000)+choices,inline(multiple?[rows.flat()]:rows))
      sessions.set(user,{id:c.id,message:post.message_id,options,version:record.version})
    }
    if((cb||text.startsWith('/'))&&['review','quiz'].includes(cmd))return ask(cmd==='quiz')
    if(cb){
      const session=sessions.get(user)
      const c=record.state.decks.flatMap(d=>d.cards).find(c=>c.id===session?.id)
      if(!c||session.message!==m.message_id||session.version!==record.version)return send('Эта карточка уже изменилась. Начните новый повтор.')
      const edit=(text,rows)=>client.call('editMessageText',{chat_id:user,message_id:m.message_id,text,link_preview_options:{is_disabled:true},...inline(rows)})
      if(cmd==='show'){
        session.shown=true
        return edit(c.q.slice(0,1250)+'\n\n'+c.a.slice(0,2500),[[button('Не помню','grade:0'),button('Помню','grade:1'),button('Легко','grade:2')]])
      }
      if(!/^(pick:[0-3]|grade:[0-2])$/.test(cmd))return
      const i=Number(cmd.split(':')[1]), quiz=cmd.startsWith('pick:')
      if(quiz?!session.options[i]:!session.shown)return
      const mark=quiz?Number(session.options[i]===c.a):i
      grade(record.state,c,mark)
      store.write(user,record);sessions.delete(user)
      return edit((quiz?(mark?'Верно!':'Правильный ответ'):'Повтор сохранён')+'\n\n'+c.a.slice(0,3000)+'\n\n'+(mark?'Карточка вернётся позже.':'Ещё раз через 10 минут.'),[[button('Дальше',quiz?'quiz':'review')],...open])
    }
    const [file,fileName]=attachment(m)
    const ai=text.startsWith('/')&&['ai','search'].includes(cmd)
    const wiki=text.startsWith('/')&&cmd==='topic'
    if(wiki&&(!arg||file))return send('Напишите /topic и тему без вложений.')
    if(text.startsWith('/')&&!ai&&!wiki)return send(prompt)
    if(!text&&!file)return send(prompt)
    if(ai&&(!arg&&!file))return send('Добавьте тему после команды или подпишите файл /ai.')
    if(file||ai)await send('Разбираю материал…',{})
    const data=file?await client.download(file):null
    const docs=[],files=[]
    if(file){
      if(ai&&provider(env)==='Gemini'&&['pdf',...pictures,...sound].includes(extension(fileName)))files.push({name:fileName,data:data.toString('base64')})
      else docs.push(...await documents(fileName,data))
    }
    if(arg)docs.push({name:'Сообщение',text:arg})
    const name=active?.name||'Мои материалы'
    const cards=wiki?await lookup(arg,()=>{},AbortSignal.timeout(30000)):ai?await generate({name,docs,files,search:cmd==='search'},env):extract(docs,active?.cards)
    if(cards.length>400)return send('Получилось больше 400 новых карточек. Пришлите документ частями.')
    const fresh=store.read(user)
    const deck=active?fresh.state.decks.find(d=>d.id===active.id):fresh.state.decks.find(d=>d.name===name)||subject(name)
    if(!deck)return send('Предмет удалён. Выберите другой и отправьте файл ещё раз.')
    const n=addCards(deck,cards)
    if(!n)return send('Новых карточек не нашлось. Пришлите факты или пары «вопрос — ответ».')
    if(!fresh.state.decks.includes(deck))fresh.state.decks.unshift(deck)
    deck.sample=false
    store.write(user,fresh)
    if(!active)store.select(user,deck.id)
    const missing=deck.cards.filter(c=>!c.a).length
    return send('Предмет «'+deck.name+'»\nДобавлено или дополнено карточек — '+n+'.'+(missing?'\nБез ответа — '+missing+'. Они не участвуют в тренировке.':'')+'\nПроверьте формулировки в приложении.')
  }
  return handle
}

export async function poll(store,allowed,env){
  const client=telegram(env.MNEMO_BOT_TOKEN),handle=handler(store,allowed,env,client)
  const me=await client.call('getMe',{})
  console.log('Telegram @'+me.username)
  if(env.MNEMO_URL)await client.call('setChatMenuButton',{menu_button:{type:'web_app',text:'Мнемо',web_app:{url:env.MNEMO_URL}}})
  let offset=0
  for(;;){
    try{
      const updates=await client.call('getUpdates',{offset,timeout:30,allowed_updates:['message','callback_query']})
      for(const update of updates){
        try{await handle(update)}
        catch(e){
          const m=update.message||update.callback_query?.message
          if(m?.chat?.type==='private')await client.call('sendMessage',{chat_id:m.chat.id,text:e instanceof Problem?e.message:'Не удалось обработать сообщение. Попробуйте ещё раз.'}).catch(()=>{})
        }
        offset=update.update_id+1
      }
    }catch{
      console.warn('Нет связи с Telegram. Повтор через 5 секунд.')
      await pause(5000)
    }
  }
}
