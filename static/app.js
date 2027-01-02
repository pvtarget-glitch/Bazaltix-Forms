const design=()=>({color:'#10b981',background:'#f4f6fb',logo:'',cover:''})
const types={file:'Вложение',name:'Имя',phone:'Телефон',email:'Электронная почта',text:'Строка',long:'Текст',select:'Список',check:'Флажок'}
function field(kind,label=types[kind],required=true){
  return {id:'f'+crypto.getRandomValues(new Uint32Array(2)).join(''),kind,label:t(label),required,options:[],parent:'',equals:''}
}
function visible(form,answers){
  const shown=new Set()
  return form.fields.filter(f=>{
    if(f.parent && (!shown.has(f.parent)||answers[f.parent]!==f.equals))return false
    shown.add(f.id)
    return true
  })
}
const templates=[
  ['repair','Ремонт техники','Зависимое поле для модели ноутбука'],
  ['visit','Запись на услугу','Услуга, контакты и удобное время'],
  ['survey','Оценка сервиса','Анонимная оценка и комментарий'],
  ['event','Регистрация','Участники и формат мероприятия'],
  ['support','Поддержка','Описание проблемы и вложение'],
  ['blank','Своя форма','Начать с имени и телефона']
]
function template(key){
  const select=(label,options)=>({...field('select',label),options:options.map(t)})
  const base=(title,description,...fields)=>({title:t(title),description:t(description),fields,crm:false})
  switch(key){
    case 'visit': return base('Запись на услугу','Мы свяжемся с вами для подтверждения записи.',field('name'),field('phone'),select('Услуга',['Консультация','Диагностика','Обслуживание']),field('text','Желаемые дата и время'))
    case 'survey': return base('Оценка сервиса','Помогите нам улучшить обслуживание.',select('Ваша оценка',['5','4','3','2','1']),field('long','Что можно улучшить?',false))
    case 'event': return base('Регистрация на мероприятие','Оставьте контакты для приглашения.',field('name'),field('email'),select('Формат участия',['Очно','Онлайн']))
    case 'support': return base('Обращение в поддержку','Приложите снимок экрана без личных данных.',field('email'),field('long','Описание проблемы'),field('file','Снимок экрана',false))
    default:return base('','',field('name'),field('phone'))
  }
}
function fileData(file){
  return new Promise((resolve,reject)=>{
    const reader=new FileReader()
    reader.onload=()=>resolve({name:file.name,content:reader.result.split(',')[1]})
    reader.onerror=()=>reject(reader.error)
    reader.readAsDataURL(file)
  })
}
function visitTicket(){
  if(window.parent===window||navigator.doNotTrack==='1'||navigator.globalPrivacyControl)return ''
  return new Promise(resolve=>{
    const {port1,port2}=new MessageChannel()
    function finish(value){port1.close();resolve(value)}
    const timeout=setTimeout(()=>finish(''),350)
    port1.onmessage=e=>{
      clearTimeout(timeout)
      finish(typeof e.data==='string'&&/^[a-f0-9]{48}$/.test(e.data)?e.data:'')
    }
    window.parent.postMessage('bz.forms.visit','*',[port2])
  }).catch(()=>'')
}
const publicId=location.pathname.startsWith('/f/')?location.pathname.split('/')[2]:''
const app=Vue.createApp({
  data:()=>({measure:false,page:0,resetKey:0,stats:[],days:30,storage:null,fileOffset:0,archived:false,config:null,step:0,startWith:"repair",workspace:"",setup:false, publicId, token:publicId?'':sessionStorage.getItem('bz.forms')||'',password:'',
    forms:[],form:null,id:'',opened:'',drag:-1,original:'',connected:false,version:'',tab:'edit',
    sent:false,busy:false,loading:true,light:false,message:'',error:false,website:'',answers:{},
    items:[],more:false,query:'',offset:0}),
  computed:{
    lang(){return locale.value},
    types(){return Object.fromEntries(Object.entries(types).map(([k,v])=>[k,t(v)]))},
    templates(){return templates.map(([k,a,b])=>[k,t(a),t(b)])},
    groups(){
      if(!this.form)return [[]]
      const pages=[[]], shown=new Set(visible(this.form,this.answers))
      for(const field of this.form.fields){
        if(field.new_page)pages.push([])
        if(shown.has(field))pages.at(-1).push(field)
      }
      const filled=pages.filter(group=>group.length)
      return filled.length?filled:[[]]
    },
    activePage(){return Math.min(this.page,this.groups.length-1)},
    lastPage(){return this.activePage===this.groups.length-1},
    palette(){
      const d=this.form.design
      const rgb=d.color.slice(1).match(/../g).map(v=>parseInt(v,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
      return {'--paper':d.background,'--bz-accent':d.color,'--ink':rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722>.179?'#000':'#fff'}
    },
    totals(){return this.stats.reduce((a,r)=>({views:a.views+r.views,count:a.count+r.submissions,max:Math.max(a.max,r.views)}),{views:0,count:0,max:1})},
    current(){return this.forms.find(f=>f.id===this.id)},
    dirty(){return !!this.form&&JSON.stringify(this.form)!==this.original},
    link(){return location.origin+'/f/'+this.id},
    embed(){return '<iframe data-bz-forms src="'+this.link+'" title="Bazaltix Forms" width="100%" height="740" style="border:0" loading="lazy"></iframe>'}
  },
  async mounted(){
    this.theme(publicId?true:localStorage.getItem('bz.theme')==='light')
    if(publicId){
      try{Object.assign(this,await this.api('/api/public/'+publicId));document.documentElement.style.background=this.form.design.background}finally{this.loading=false}
    }else{
      window.onbeforeunload=e=>{if(this.token&&this.dirty){e.preventDefault();e.returnValue=''}}
      if(this.token){
        const match=location.hash.match(/^#reply=([a-f0-9]{32})\.([a-f0-9-]{36})$/)
        await this.reload(match?.[1])
        if(match&&this.id===match[1]){
          history.replaceState(null,'','/')
          await this.inbox(0,match[2])
          await this.$nextTick()
          document.getElementById('reply-'+match[2])?.focus()
        }
      }
    }
  },
  methods:{
    t,
    toggleLang(){
      locale.value=this.lang==='ru'?'en':'ru'
      document.documentElement.lang=this.lang
      try{localStorage.setItem('bz.forms.lang',this.lang)}catch{}
    },
    go(delta){
      this.page=this.activePage+delta
      if(publicId)window.scrollTo(0,0)
    },
    advance(){
      if(this.lastPage)this.submit()
      else this.go(1)
    },
    percent(n,d){return d?(n*100/d).toFixed(1)+'%':'—'},
    size(bytes){return (bytes/1048576).toFixed(2)+' MiB'},
    date(value){return new Date(value).toLocaleString(this.lang)},
    async brandImage(key,event){
      const file=event.target.files[0]
      event.target.value=''
      if(!file)return
      if(file.size>5*1024**2||!['image/png','image/jpeg'].includes(file.type))return this.notify('Выберите PNG или JPEG до 5 МБ.',true)
      const form=this.form
      try{
        const bitmap=await createImageBitmap(file)
        const canvas=document.createElement('canvas')
        const scale=Math.min(1,(key==='logo'?256:1440)/Math.max(bitmap.width,bitmap.height))
        canvas.width=Math.max(1,Math.round(bitmap.width*scale))
        canvas.height=Math.max(1,Math.round(bitmap.height*scale))
        const ctx=canvas.getContext('2d')
        if(key==='cover'){ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height)}
        ctx.drawImage(bitmap,0,0,canvas.width,canvas.height)
        bitmap.close()
        let url=canvas.toDataURL(key==='logo'?'image/png':'image/jpeg',.84)
        if(url.length>(key==='logo'?200000:700000))return this.notify('Выберите изображение меньшего размера.',true)
        form.design[key]=url
      }catch{this.notify('Не удалось прочитать изображение.',true)}
    },
    async manage(action){
      if(this.dirty&&!confirm(t('Продолжить без сохранения изменений?')))return
      if(action==='archive'&&!confirm(t('Закрыть приём ответов и переместить форму в архив?')))return
      this.busy=true
      try{
        const result=await this.api('/api/forms/'+this.id+'/manage?action='+action+'&rev='+this.current.rev,{})
        await this.reload(result.id)
      }finally{this.busy=false}
    },
    async analytics(n=this.days){
      this.days=n
      const id=this.id
      const rows=await this.api('/api/forms/'+id+'/stats?days='+n)
      if(this.id!==id||this.days!==n)return
      this.stats=rows;this.tab='stats'
    },
    async files(offset){
      this.storage=await this.api('/api/storage?offset='+offset)
      this.fileOffset=offset;this.tab='storage'
    },
    async removeFile(file){
      if(!confirm(t('Удалить вложение без возможности восстановления? Ответ останется.')+' '+file.name))return
      this.busy=true
      try{
        await this.api('/api/files/'+file.eid,undefined,false,'DELETE')
        await this.files(this.fileOffset&&this.storage.items.length===1?this.fileOffset-30:this.fileOffset)
      }finally{this.busy=false}
    },
    async cmsCatalog(){
      this.busy=true
      try{
        const forms=await this.api('/api/cms-catalog')
        const data=JSON.stringify({format:'bazaltix.forms/1',origin:location.origin,forms})
        const blob=new Blob([data],{type:'application/json'})
        if(blob.size>1048576)return this.notify('Каталог превышает 1 МиБ',true)
        this.saveFile(blob,'bazaltix-forms.json')
      }finally{this.busy=false}
    },
    async backup(){
      this.busy=true
      try{this.saveFile(await this.api('/api/backup',null,true),'forms-'+Date.now()+'.bzf')}
      finally{this.busy=false}
    },
    async restore(event){
      const file=event.target.files[0]
      event.target.value=''
      if(!file||!confirm(t('Добавить формы и ответы из копии как новые черновики?')))return
      if(this.dirty&&!confirm(t('Продолжить без сохранения изменений?')))return
      this.busy=true
      try{
        const result=await this.api('/api/restore',file)
        await this.reload()
        this.notify(t('Добавлено форм')+' · '+result.forms+' / '+t('Ответы')+' · '+result.replies)
      }finally{this.busy=false}
    },

    theme(value){
      this.light=typeof value==='boolean'?value:!this.light
      document.documentElement.dataset.theme=this.light?'light':'dark'
      if(!publicId)localStorage.setItem('bz.theme',document.documentElement.dataset.theme)
    },
    notify(text,error=false){
      this.error=error;this.message=t(text)
      clearTimeout(this.timer)
      this.timer=setTimeout(()=>this.message='',6000)
    },
    async api(path,body,blob=false,method=body?'POST':'GET'){
      const headers={'Content-Type':body instanceof File?'application/octet-stream':'application/json'}
      if(this.token)headers.Authorization='Bearer '+this.token
      try{
        const res=await fetch(path,{headers,method,body:body instanceof File?body:body?JSON.stringify(body):undefined})
        if(!res.ok){
          if(res.status===401)this.clear()
          const {detail}=await res.json().catch(()=>({}))
          const errors={502:detail,507:detail,400:'Проверьте подключение CRM.',401:'Проверьте пароль или войдите заново.',404:'Форма недоступна.',
            409:'Данные изменились. Обновите страницу.',413:'Слишком большой объём данных.',429:'Слишком много запросов. Повторите через минуту.',
            422:publicId?(t('Проверьте значение поля')+(typeof detail==='string'?' «'+detail+'»':'')):'Проверьте название, подписи, варианты и условия полей.'}
          if(path==='/api/restore'&&res.status===422)throw Error('Некорректная или неполная копия')
          if(path.startsWith('/api/settings')&&typeof detail==='string'&&res.status===422)throw Error(detail)
          throw Error(errors[res.status]||'Не удалось выполнить запрос')
        }
        return blob?await res.blob():await res.json()
      }catch(e){this.notify(e instanceof TypeError?'Нет связи с сервером':e.message,true);throw e}
    },
    clear(){
      this.tab='edit';this.token='';sessionStorage.removeItem('bz.forms');this.form=null;this.forms=[];this.items=[];this.config=null;this.setup=false;this.workspace=''
    },
    async login(){
      this.busy=true
      try{
        this.token=(await this.api('/api/login',{password:this.password})).token
        this.password='';sessionStorage.setItem('bz.forms',this.token);await this.reload()
      }finally{this.busy=false}
    },
    async logout(){
      if(this.dirty&&!confirm(t('Выйти без сохранения?')))return
      try{await this.api('/api/logout',{})}finally{this.clear()}
    },
    async reload(id){
      const state=await this.api('/api/forms')
      this.workspace=state.workspace;this.forms=state.forms;this.version=state.version;this.connected=state.connected
      this.choose(this.forms.find(f=>f.id===id)||this.forms[0],true)
      if(state.setup)await this.settings(true)
    },
    async settings(first=false){
      const cfg=await this.api('/api/settings')
      this.config={...cfg,key:'',password:'',bot:''}
      this.setup=first
      this.step=1
      this.previous=this.tab
      this.tab='settings'
    },
    async configure(){
      if(this.busy)return
      this.busy=true
      try{
        const {hasBot,hasPassword,hasKey,...body}=this.config
        const saved=await this.api('/api/settings',body)
        this.config={...saved,key:'',password:'',bot:''}
        this.workspace=saved.workspace;this.connected=saved.crm
        if(this.setup){
          this.setup=false;this.apply(this.startWith)
        }
        this.notify('Настройки сохранены')
      }finally{this.busy=false}
    },
    async test(channel){
      this.busy=true
      try{await this.api('/api/settings/test/'+channel,{});this.notify('Тестовое сообщение отправлено')}
      finally{this.busy=false}
    },
    apply(key){
      if(this.dirty&&!confirm(t('Заменить текущие поля шаблоном?')))return
      this.choose(null,true)
      if(key==='repair')this.workshop()
      else{
        this.form=template(key)
        this.form.design??=design()
      this.opened=this.form.fields[0].id
      }
    },
    async getFile(row){
      const blob=await this.api('/api/files/'+row.id,null,true)
      this.saveFile(blob,row.file)
    },
    alertStatus(value){
      return t({sent:'отправлено',pending:'в очереди',failed:'ошибка',cancelled:'отменено',retry:'повтор'}[value])
    },
    choose(item,force=false){
      if(!force&&(this.busy||(this.dirty&&!confirm(t('Оставить изменения без сохранения?')))))return
      this.page=0;this.resetKey++;this.archived=!!item?.archived
      this.id=item?.id||''
      this.form=item?JSON.parse(JSON.stringify(item.draft)):{title:'',description:'',crm:false,fields:[field('name'),field('phone')]}
      this.form.design??=design()
      this.opened=this.form.fields[0].id
      this.original=JSON.stringify(this.form)
      this.tab='edit';this.answers={};this.items=[];this.query=''
    },
    workshop(){
      if(this.dirty&&!confirm(t('Заменить текущие поля шаблоном?')))return
      const device=field('select','Что нужно отремонтировать?')
      device.options=['Ноутбук','Телефон','Другое'].map(t)
      const model={...field('text','Модель ноутбука'),parent:device.id,equals:device.options[0]}
      this.form={design:design(),title:t('Заявка на ремонт'),description:t('Оставьте контакты, и мастер свяжется с вами.'),crm:false,
        fields:[field('name'),field('phone'),device,model,field('long','Описание проблемы',false)]}
      this.page=0;this.opened=device.id;this.answers={}
    },
    parents(i){return this.form.fields.slice(0,i).filter(f=>f.kind==='select')},
    add(kind){
      const f=field(kind,t(types[kind]))
      this.form.fields.push(f);this.opened=f.id
    },
    remove(i){
      if(this.form.fields.some(f=>f.parent===this.form.fields[i].id))return this.notify('Сначала снимите условие у зависимого поля.',true)
      this.form.fields.splice(i,1)
    },
    move(from,to){
      if(from<0||from===to)return
      const fields=this.form.fields.slice()
      fields.splice(to,0,fields.splice(from,1)[0])
      if(fields.some((f,i)=>f.parent&&!fields.slice(0,i).some(p=>p.id===f.parent)))return this.notify('Зависимое поле должно идти после списка.',true)
      this.form.fields=fields
    },
    async save(action){
      if(action==='close'&&!confirm(t('Сохранить текущий черновик и закрыть приём ответов?')))return
      const fields=this.form.fields
      if(!fields.length||!this.form.title.trim())return this.notify('Укажите название и добавьте хотя бы одно поле.',true)
      if(this.form.crm&&!['phone','name'].every(k=>{
        const m=fields.filter(f=>f.kind===k)
        return m.length===1&&m[0].required&&!m[0].parent
      }))return this.notify('CRM требует по одному обязательному полю «Имя» и «Телефон» без условий.',true)
      this.busy=true
      try{
        const {id}=await this.api('/api/forms?action='+action+'&id='+this.id+'&rev='+(this.current?.rev||0),this.form)
        await this.reload(id)
        if(action==='publish')this.tab='share'
        this.notify({publish:'Форма опубликована',draft:'Черновик сохранён',close:'Приём закрыт'}[action])
      }finally{this.busy=false}
    },
    async copy(text){
      try{await navigator.clipboard.writeText(text);this.notify('Скопировано')}
      catch{this.notify('Выделите текст и скопируйте вручную.',true)}
    },
    async submit(){
      if(this.busy)return
      this.busy=true
      try{
        const fields=visible(this.form,this.answers)
        const file=fields.find(f=>f.kind==='file')
        const input=file && this.answers[file.id]
        if(input && input.size>2097152)return this.notify('Выберите файл до 2 МБ.',true)
        const upload=input?await fileData(input):null
        const answers=Object.fromEntries(fields.filter(f=>f.kind!=='file').map(f=>[f.id,this.answers[f.id]||'']))
        const visit=this.measure?await visitTicket():''
        await this.api('/api/public/'+publicId,{version:this.version,answers,upload,website:this.website,...(visit?{visit}:{})})
        this.sent=true
      }finally{this.busy=false}
    },
    path(){return '/api/forms/'+this.id+'/replies?q='+encodeURIComponent(this.query)},
    async inbox(offset,focus){
      const id=this.id
      const list=await this.api(this.path()+'&offset='+offset+(focus?'&focus='+encodeURIComponent(focus):''))
      offset=list.offset
      if(id!==this.id)return
      this.offset=offset;this.tab='inbox';this.items=list.items;this.more=list.more
      if(!this.query&&!offset&&!list.more)this.current.count=list.items.length
    },
    async download(ext){
      const blob=await this.api(this.path()+'&export='+ext,null,true)
      this.saveFile(blob,'forms-'+this.id+'.'+ext)
    },
    saveFile(blob,name){
      const a=document.createElement('a')
      a.href=URL.createObjectURL(blob);a.download=name;a.click()
      setTimeout(()=>URL.revokeObjectURL(a.href),10000)
    },
    async retry(id){await this.api('/api/retry/'+id,{});await this.inbox(this.offset)},
    status(r){
      if(r.blocked)return t('CRM отключена или адрес изменился')
      if(r.order)return t('Заказ · ')+r.order
      if(r.state==='local')return t('Только Forms')
      if(r.state==='pending')return t('В очереди CRM')
      return 'CRM · '+(r.state==='network'?t('нет связи'):'HTTP '+r.state)+(r.due?t(' · повтор в ')+new Date(r.due*1000).toLocaleTimeString():'')
    }
  }
})
app.component('questions',{template:'#questions',props:['form','answers','page','groups'],methods:{visible,t}})
app.config.errorHandler=(e,vm)=>{if(!vm?.$root.message)vm?.$root.notify('Ошибка интерфейса. Обновите страницу.',true)}
app.mount('#app')
