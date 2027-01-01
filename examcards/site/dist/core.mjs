export const kinds = ['math','bio','history','physics','language','other']
export const id = () => crypto.randomUUID()
export const clean = s => String(s ?? '').replace(/\s+/g,' ').trim()
export const norm = s => clean(s).toLowerCase().replace(/ё/g,'е').replace(/[«»„“”"]/g,'').replace(/[?.!]+$/,'')
export function count(n, one, few, many) {
  return n+' '+(n%100>=11 && n%100<=14 ? many : n%10===1 ? one : n%10>=2 && n%10<=4 ? few : many)
}
export function dateKey(date = new Date()) {
  const d = new Date(date)
  return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-')
}
export function subject(name,kind='other',exam='') {
  return {id:id(), name:clean(name).slice(0,80), kind, exam, cards:[]}
}
export function card(q,a,source='',topic='') {
  return {id:id(),q:clean(q),a:clean(a),source:clean(source).slice(0,220),topic:clean(topic).slice(0,90),level:0,due:0,star:false}
}
export const ready = (c,now=Date.now()) => Boolean(c.a) && c.due<=now
export const learned = c => c.level>=2
export function grade(state, c, value, now=Date.now(), day=dateKey(now)) {
  const intervals = [0,1,3,7,14,30,60,120]
  c.level = value===0 ? 0 : Math.min(intervals.length-1,c.level+value)
  c.due = now + (c.level ? intervals[c.level]*86400000 : 600000)
  let entry = state.history.find(h=>h.day===day)
  if (!entry) state.history.push(entry={day, total:0, correct:0})
  entry.total++
  if(value) entry.correct++
}
export function streak(state) {
  const days = new Set(state.history.map(h=>h.day))
  let day=new Date(), n=0
  if(!days.has(dateKey(day))) day.setDate(day.getDate()-1)
  while(days.has(dateKey(day))) { n++;day.setDate(day.getDate()-1) }
  return n
}
export function shuffle(items) {
  const a=[...items]
  for (let i=a.length-1;i>0;i--) { const j=Math.floor(Math.random()*(i+1)); [a[i],a[j]]=[a[j],a[i]] }
  return a
}
export function quizOptions(c,deck) {
  const others=[...new Set(deck.cards.map(i=>i.a).filter(a=>a&&norm(a)!==norm(c.a)))]
  return shuffle([c.a,...shuffle(others).slice(0,3)])
}
export function addCards(deck,cards) {
  const indexed=new Map(deck.cards.map(c=>[norm(c.q),c]))
  let added=0
  for (const c of cards) {
    const key=norm(c.q), prev=indexed.get(key)
    if (!key) continue
    if (prev) {
      if (!prev.a && c.a) {prev.a=c.a;prev.source=c.source;added++}
      continue
    }
    deck.cards.push(c)
    indexed.set(key,c)
    added++
  }
  return added
}
export function initial(samples=true) {
  const decks=[]
  if(samples) for(const [name,kind,topic,pairs] of [
    ['Математика','math','Производные',[
      ['Чему равна производная постоянной функции?','0'],
      ['Чему равна производная функции x²?','2x'],
      ['Чему равна производная sin x?','cos x'],
      ['Чему равна производная cos x?','−sin x'],
      ['Чему равна производная ln x при x > 0?','1/x'],
      ['Чему равна производная eˣ?','eˣ'],
      ['Как найти производную произведения функций u и v?','u′v + uv′'],
      ['Как найти производную частного u/v при v ≠ 0?','(u′v − uv′) / v²']
    ]],
    ['Биология','bio','Строение клетки',[
      ['В какой органелле у растений происходит фотосинтез?','В хлоропласте'],
      ['Где в клетке происходит сборка белка из аминокислот?','На рибосомах'],
      ['Где хранится основная часть ДНК эукариотической клетки?','В ядре'],
      ['Где у эукариот протекает цикл Кребса?','В матриксе митохондрий'],
      ['Где в клетке протекает гликолиз?','В цитозоле'],
      ['Где у животных происходит внутриклеточное переваривание макромолекул?','В лизосомах']
    ]],
    ['История России','history','Основные даты',[
      ['В каком году произошло Крещение Руси по традиционной датировке?','988 год'],
      ['В каком году состоялась Куликовская битва?','1380 год'],
      ['В каком году Пётр I основал Санкт-Петербург?','1703 год'],
      ['В каком году в России отменили крепостное право?','1861 год']
    ]]
  ]) {
    const d=subject(name,kind)
    d.sample=true
    d.cards=pairs.map(([q,a])=>card(q,a,'Стартовый набор',topic))
    decks.push(d)
  }
  return {decks,history:[]}
}

const title=/^(?:билет|лекция|глава|тема|раздел|семинар)\s*(?:№\s*)?\d+[.: ]*[^?]{0,78}$/iu
const question=/^(?:кто|что|как(?:ая|ое|ой|ие|ов[аы]?)?|почему|зачем|сколько|когда|где|чем|дайте|опишите|назовите|объясните|раскройте|перечислите|сформулируйте)\s/iu
const strip=s=>clean(s.replace(/^(?:[-*•▪–]\s+|(?:вопрос\s*)?\d{1,3}[.)]\s*|вопрос\s*:\s*)/iu,'').replace(/\*\*|__/g,''))
const keys=s=>[...new Set(norm(s).match(/[\p{L}\d]{4,}/gu)?.filter(w=>!/^что|такое|како|каки|кото|основн|между|назов|опиши|объясн|функци[яиюй]|является|происход/u.test(w)).map(w=>w.slice(0,Math.max(4,Math.ceil(w.length*.65)))) ?? [])]
function answerFor(q, facts) {
  const words=keys(q)
  if (!words.length) return null
  let match=null,best=0
  for(const item of facts) {
    const hits=words.filter(w=>item.index.includes(w)).length
    if(hits/words.length<0.6)continue
    const score=hits + (item.term&&words.some(w=>item.term.includes(w)) ? 2 : 0)
    if(score>best) {match=item;best=score}
  }
  return match
}

// The local mode only copies actual answers, matching excerpts or gaps in source sentences.
export function extract(materials, existing=[]) {
  const facts=[], pending=[], made=[]
  for(const c of existing){
    if(c.a)facts.push({answer:c.a,source:c.source,index:norm(c.q+' '+c.a),term:norm(c.q)})
    else pending.push(card(c.q,'',c.source,c.topic))
  }
  for(const {name,text,program} of materials) {
    let topic='', last, list=program
    const push=(q,a='',term='')=>{
      const item=card(q,a,name,topic)
      made.push(item)
      if(a) facts.push({answer:a,source:name,index:norm(term+' '+a),term:norm(term)})
      else pending.push(item)
      last=item
    }
    const rows=text.replace(/\r\n?/g,'\n').replace(/(\p{Ll})-\n(?=\p{Ll})/gu,'$1').split('\n')
    for(const raw of rows) {
      const line=strip(raw)
      if(line.length<2 || /^\d+$/.test(line))continue
      if(/^(?:программа экзамена|вопросы (?:к|для) (?:зач[её]ту|экзамену|экзамена))[:.]?$/iu.test(line)){list=true;continue}
      if(title.test(line)||/^#{1,4}\s/.test(line)) { topic=line.replace(/^#+\s*/,''); last=null;continue }
      if(last&&!last.a&&/^ответ\s*[:—-]\s*/iu.test(line)){
        last.a=clean(line.replace(/^ответ\s*[:—-]\s*/iu,''))
        facts.push({answer:last.a,source:name,index:norm(last.q+' '+last.a)})
        continue
      }
      const qa=line.match(/^(.{2,500}?\?)\s+(?:[-—–]\s*|ответ\s*:\s*)?(.+)$/iu)
      const tab=raw.match(/^([^\t]{1,240})\t+(.+)$/)
      if(tab) {push(strip(tab[1]),tab[2]);continue}
      if(qa&&!qa[2].includes('?')){push(qa[1],qa[2]);continue}
      if(list||line.endsWith('?')) {
        for(const q of line.split(/(?<=\?)\s+/)) if(q.length>1) push(q)
        continue
      }
      if(last&&!last.a&&!question.test(line)&&!/^.+?(\s[—–-]\s|: )/.test(line)&&!/^(\d+[.)]|[-•])/.test(raw.trim())) {
        last.a=line
        facts.push({answer:line,source:name,index:norm(last.q+' '+line)})
        continue
      }
      for (const s of line.split(/(?<=[.!;])\s+(?=[\p{Lu}\d])/u)) {
        const def=s.match(/^(.{1,105}?)(?:\s*[—–]\s*|\s+-\s+|\s*:\s+|\s+это\s+|\s*={1,2}>\s*)(?:это\s+)?(.+)$/iu)
        if(def && !/^\d+$/.test(def[1]) && def[1].split(' ').length<=12) {
          const term=def[1].trim()
          const q=term.endsWith('?') ? term : question.test(term) ? term+'?' : 'Что такое «'+term+'»?'
          push(q,def[2],term)
        } else if(s.endsWith('?')||question.test(s)) push(s)
        else {
          const tokens=[...s.matchAll(/[\p{L}\d]+(?:[-.,]\d+)*/gu)]
          if(tokens.length<3) {
            if(s.length>4) push(s)
            continue
          }
          const number=tokens.find(t=>/^\d{3,4}$/.test(t[0]))
          const word=number||tokens.filter(t=>!/^(котор|явля|кажд|опред|назыв|может|между|имее|одн|представ|всегда|поэтому)/iu.test(t[0])).sort((a,b)=>b[0].length-a[0].length)[0]||tokens[0]
          const q=s.slice(0,word.index)+'____'+s.slice(word.index+word[0].length)
          push(q,word[0])
          facts.at(-1).answer=s
          facts.at(-1).index=norm(s)
        }
      }
    }
  }
  if(facts.length*pending.length>2000000)throw Error('Слишком много вопросов. Разделите материал на части.')
  const original=new Set(made)
  for(const c of pending) if(!c.a){
    const match=answerFor(c.q,facts)
    if(match){
      c.a=match.answer;c.source=(match.source+' · сверить по тексту').slice(0,220)
      if(!original.has(c))made.push(c)
    }
  }
  const unique={cards:[]}
  addCards(unique,made)
  return unique.cards
}

export function validState(s) {
  const str=(v,len)=>typeof v==='string'&&v.length<=len
  const ids=new Set()
  const fresh=v=>typeof v==='string'&&/^[a-zA-Z0-9-]{1,64}$/.test(v)&&!ids.has(v)&&ids.add(v)
  return Array.isArray(s?.decks)&&Array.isArray(s.history)&&s.decks.every(d=>fresh(d?.id)&&
    str(d.name,80)&&d.name.trim()&&kinds.includes(d.kind)&&str(d.exam,10)&&(!d.exam||/^\d{4}-\d\d-\d\d$/.test(d.exam)&&Number.isFinite(Date.parse(d.exam)))&&
    Array.isArray(d.cards)&&d.cards.every(c=>fresh(c?.id)&&str(c.q,4000)&&c.q.trim()&&str(c.a,8000)&&str(c.topic,90)&&str(c.source,220)&&
      Number.isInteger(c.level)&&c.level>=0&&c.level<=7&&Number.isSafeInteger(c.due)&&c.due>=0&&c.due<8640000000000000&&typeof c.star==='boolean'))&&
    s.history.every(h=>/^\d{4}-\d\d-\d\d$/.test(h?.day)&&Number.isSafeInteger(h.total)&&h.total>=0&&Number.isSafeInteger(h.correct)&&h.correct>=0&&h.correct<=h.total)
}
