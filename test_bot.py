import unittest
from unittest.mock import patch
import bot


def page(body, semesters=None):
    if semesters is None:
        semesters = ['Нет данных']*7
    tabs = ''.join(f'<a href="#s{i}">{i} семестр</a><div id="s{i}">{v}</div>' for i,v in enumerate(semesters,1))
    return bot.BeautifulSoup(tabs+f'<a href="#debt">Задолженность</a><div id="debt">{body}</div><div>Другой семестр</div>', 'html.parser')


def card(name, sem=6, status='Неявка'):
    return f'''<section><h5><span class="badge">{status}</span>{name}</h5>
    <div><b>Семестр:</b><span>{sem}</span><b>Итоговое испытание:</b>Зачет
    <b>Дата:</b>01.01.2026 <b>Преподаватель:</b>Иванов</div></section>'''


a = card('Алгебра')
b = card('Геометрия')
c = card('Физика')


class Tests(unittest.TestCase):
    def test_change(self):
        old = bot.parse(page(a+b))
        now = bot.parse(page(b+c))
        lines = bot.summary(old,now)
        self.assertEqual(len(now),2)
        self.assertIn('Физика',lines[1])
        self.assertIn('Алгебра',lines[2])
        self.assertTrue(all('Преподаватель: Иванов' in line for line in lines[1:-1]))

    def test_teachers(self):
        rows = bot.parse(page(a+b.replace('Иванов','Петров &amp; Сидоров')))
        old = {k:v.splitlines()[0] for k,v in rows.items()}
        msg = bot.summary(old,rows)
        self.assertIn('не изменился',msg[1])
        self.assertIn('Иванов',msg.blocks[2])
        self.assertIn('Петров &amp; Сидоров',msg.blocks[3])
        self.assertNotIn('Иванов',msg.blocks[3])
        self.assertIn('не указан в ЛК',str(bot.parse(page(a.replace('Иванов','')))))

    def test_same(self):
        old = bot.parse(page(a))
        self.assertIn('Первая проверка',bot.summary(None,old)[1])
        self.assertIn('не изменился',bot.summary(old,old)[1])

    def test_semesters(self):
        self.assertEqual(len(bot.parse(page(a+card('Алгебра',7)))),2)

    def test_errors(self):
        for body in ['',a+a,a+'<div>Семестр: 4</div>', 'Ошибка сервиса',a.replace('badge','unknown')]:
            with self.assertRaises(bot.Problem):
                bot.parse(page(body))

    def test_empty(self):
        self.assertEqual(bot.parse(page('Задолженностей нет.')),{})

    @patch('bot.LOCK')
    @patch('bot.time.sleep')
    @patch('bot.visit')
    def test_recheck(self,visit,sleep,lock):
        lock.exists.return_value=False
        form=bot.BeautifulSoup('<form method="post"><input name="login"><input name="password"></form>','html.parser')
        visit.side_effect=[(bot.URL,form),(bot.URL,page(b)),(bot.URL,page(a+b))]
        with self.assertRaisesRegex(bot.Problem,'различаются'):
            bot.fetch(dict(login='test',password='test'),bot.parse(page(a+b)))

    @patch('bot.telegram')
    @patch('bot.time.sleep')
    def test_long(self,sleep,tg):
        bot.send(dict(token='test',chat=1),['я'*200]*30)
        self.assertGreater(tg.call_count,1)
        for call in tg.call_args_list:
            self.assertLess(len(call.kwargs['text']),4096)

    @patch('bot.telegram')
    def test_format(self,tg):
        bot.send(dict(token='test',chat=1),bot.summary(None,bot.parse(page(card('A &amp; B')))))
        params=tg.call_args.kwargs
        self.assertIn('A &amp; B',params['text'])
        self.assertEqual(params['parse_mode'],'HTML')
        self.assertEqual(params['reply_markup']['inline_keyboard'][-1][0]['url'],bot.URL)

    def test_owner(self):
        chat = dict(type='private', id=11)
        msg = {'chat':chat,'from':{'id':11},'text':'/check'}
        self.assertEqual(bot.command(dict(message=msg),11),'check')
        self.assertIsNone(bot.command(dict(message=msg),12))
        cb = {'callback_query':{'message':msg,'from':{'id':12},'data':'check'}}
        self.assertIsNone(bot.command(cb,11))
        cb['callback_query']['from']['id']=11
        self.assertEqual(bot.command(cb,11),'check')
        msg['text']='/next'
        self.assertEqual(bot.command(dict(message=msg),11),'next')
        chat['type']='group'
        self.assertIsNone(bot.command(cb,11))

    @patch('bot.send')
    @patch('bot.fetch',return_value={})
    @patch('bot.time.time',return_value=1000)
    def test_reset(self,clock,fetch,send):
        import tempfile,json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            paths={k:Path(d)/k for k in ('SCHEDULE','CONFIG','STATE')}
            with patch.multiple(bot,HOME=Path(d),**paths):
                bot.save(bot.CONFIG,{})
                self.assertEqual(bot.run_check(5000),11800)
                self.assertEqual(json.loads(bot.SCHEDULE.read_text()),11800)
                clock.return_value=3000
                self.assertEqual(bot.run_check(11800),13800)
                self.assertEqual(json.loads(bot.SCHEDULE.read_text()),13800)
                send.side_effect=RuntimeError()
                self.assertEqual(bot.run_check(13800),13800)
                self.assertEqual(json.loads(bot.SCHEDULE.read_text()),13800)

def attempt(grade, date='01.01.2026', extra=''):
    return f'''<li class="list-group-item"><h5>Математика<div><span class="badge">{grade}</span>{extra}</div></h5>
    <div class="row"><div>Итоговое испытание:</div><div>Зачет</div></div>
    <div class="row"><div>Дата:</div><div>{date}</div></div>
    <div class="row"><div>Преподаватель:</div><div>Петров</div></div></li>'''


class AllTerms(unittest.TestCase):
    def test_all(self):
        rows=bot.parse(page(card('Математика',1),[attempt('Неявка')]*8))
        self.assertEqual(len(rows),8)
        self.assertEqual(rows.semesters[-1],8)
        self.assertIn('Петров',list(rows.values())[-1])

    def test_retake(self):
        pending=attempt('Не выставлено',extra='<span class="badge">Предварительно</span>')
        failed=attempt('Не зачтено')
        passed=attempt('Зачтено','02.01.2026','<span class="badge">Перезачет / пересдача</span>')
        for items in (passed+failed,failed+passed,pending):
            self.assertFalse(bot.parse(page('Задолженностей нет.',[items])))
        self.assertEqual(len(bot.parse(page('Задолженностей нет.',[pending+failed]))),1)

    def test_partial(self):
        for terms in ([],[''],[attempt('???')]):
            with self.assertRaises(bot.Problem):
                bot.parse(page('Задолженностей нет.',terms))

class TimetableTests(unittest.TestCase):
    @patch('bot.timetable_api')
    def test_future_debt(self,factory):
        full='Соколова Анна Олеговна'
        rows=bot.parse(page(card('Математика',1).replace('Иванов',full),[attempt('Неявка')]))
        original=dict(rows)
        short='Соколова А О'
        def api(method,**kw):
            if method=='current-week': return 17
            if method=='autocomplete': return {'teachers':['Соколова А В',short]}
            self.assertEqual(kw['filter'],short)
            return {'weeks':{'17':{'days':[{'day':2,'lessons':[[dict(teacher=short,room='1-205')]]}]}}}
        factory.return_value=api
        bot.lookup_rooms(None,rows)
        text=bot.summary({},rows).blocks[1]
        self.assertIn(full,text)
        self.assertNotIn('Петров',text)
        self.assertIn('1-205',text)
        self.assertIn('Расписание',text)
        self.assertEqual(rows,original)

    @patch('bot.timetable_api',side_effect=TimeoutError)
    def test_failure_keeps_teacher(self,_):
        rows=bot.parse(page(a.replace('Иванов','Соколов Игорь Иванович')))
        bot.lookup_rooms(None,rows)
        text=bot.summary({},rows).blocks[1]
        self.assertIn('Соколов Игорь Иванович',text)
        self.assertIn('временно недоступно',text)

    def test_expired_slot(self):
        short='Примеров А А'
        data={'weeks':{'16':{'days':[{'day':2,'lessons':[[dict(teacher=short,room='2-001')]]}]}}}
        now=bot.datetime(2026,12,23,9,49,tzinfo=bot.LOCAL)
        self.assertIn('Сейчас',bot.next_class(data,17,now,short))
        self.assertNotIn('2-001',bot.next_class(data,17,now+bot.timedelta(minutes=1),short))

class Assistant(unittest.TestCase):
    def test_calendar(self):
        ts=bot.datetime(2026,12,23,9,tzinfo=bot.LOCAL).timestamp()
        first=ts+86400
        cal={'asof':ts,'days':['2026-12-24'],'group':[[first,'1','Тест','Преподаватель']],
             'staff':{'ФИО':[[first,'1','',''],[first+5400,'2','','']]}}
        view=bot.calendar_view(cal,'plan',ts)
        self.assertIn('Окно',view)
        self.assertIn('У группы пара',view)
        cal['days']=[]
        self.assertNotIn('Окно',bot.calendar_view(cal,'plan',ts))
        self.assertIn('недоступно',bot.calendar_view(cal,'today',ts))

    def test_grade(self):
        old=bot.parse(page(card('Математика',1),[attempt('Неявка')]))
        now=bot.parse(page('Задолженностей нет.',[attempt('Хорошо')]))
        self.assertIn('Оценка: Хорошо',bot.summary(old,now).blocks[1])

    @patch('bot.reply')
    def test_notes_and_stats(self,reply):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d,patch('bot.HOME',Path(d)):
            rows=bot.parse(page(a))
            bot.note_menu({},rows,'notes','',100)
            k=next(iter(rows))
            edit='edit:'+bot.read_data('ids',{})[k]
            bot.note_menu({},rows,edit,'',101)
            bot.note_menu({},rows,'input','Практика',102)
            self.assertEqual(bot.read_data('notes',{})[k],'Практика')
            bot.history_update({},rows,101)
            bot.history_update(rows,{},102)
            self.assertIn('Закрыто: 1',bot.statistics({},103))

    @patch('bot.reply')
    def test_reminders(self,reply):
        import tempfile
        from pathlib import Path
        ts=bot.datetime(2026,12,23,9,30,tzinfo=bot.LOCAL).timestamp()
        with tempfile.TemporaryDirectory() as d,patch('bot.HOME',Path(d)):
            item=[ts+1800,'123','','']
            bot.store_data('calendar',{'asof':ts,'staff':{'ФИО':[item,item]}})
            bot.tick({},ts-2)
            reply.assert_not_called()
            bot.tick({},ts)
            bot.tick({},ts+25)
            self.assertEqual(reply.call_count,1)
            bot.tick({},ts+400)
            self.assertIn('снова на связи',reply.call_args.args[1])
            bot.store_data('options',{'recovery':False})
            bot.tick({},ts+37800)
            bot.tick({},ts+37820)
            self.assertEqual(reply.call_count,3)
            self.assertIn('План на завтра',reply.call_args.args[1])

    def test_quiet(self):
        ts=bot.datetime(2026,12,23,23,12,tzinfo=bot.LOCAL).timestamp()
        self.assertEqual(bot.local(bot.effective_due(ts,{'quiet':True})).strftime('%d %H:%M'),'24 08:00')
        self.assertEqual(bot.effective_due(ts,bot.OPTIONS),ts)

    @patch('bot.telegram')
    def test_all_menu_buttons(self,tg):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d,patch('bot.HOME',Path(d)):
            ts=bot.time.time()
            for row in bot.MAIN['inline_keyboard']:
                for btn in row:
                    cb={'from':{'id':11},'message':{'chat':{'id':11,'type':'private'}},'data':btn['callback_data']}
                    action=bot.command({'callback_query':cb},11)
                    self.assertIsNotNone(action)
                    self.assertIsNone(bot.command({'callback_query':cb},10))
                    if action!='check':
                        tg.reset_mock()
                        bot.handle(dict(token='test',chat=11),action,{},ts+120,ts)
                        self.assertTrue(tg.called)
                        self.assertIn('reply_markup',tg.call_args.kwargs)

class PersistentMenu(unittest.TestCase):
    def test_text_buttons(self):
        self.assertTrue(bot.BOTTOM['is_persistent'])
        self.assertFalse(bot.BOTTOM['one_time_keyboard'])
        msg={'chat':{'type':'private','id':10},'from':{'id':10}}
        for line,expected in zip(bot.BOTTOM['keyboard'],bot.MAIN['inline_keyboard']):
            for button,target in zip(line,expected):
                msg['text']=button['text']
                self.assertEqual(bot.command({'message':msg},10),target['callback_data'])
                self.assertIsNone(bot.command({'message':msg},11))
        msg['text']='Сдать отчёт в пятницу'
        self.assertEqual(bot.command({'message':msg},10),'input')
        msg['text']='/start'
        self.assertEqual(bot.command({'message':msg},10),'menu')


class Configuration(unittest.TestCase):
    @patch('bot.GROUP', '')
    def test_group(self):
        with self.assertRaises(bot.Problem):
            bot.set_group({})
        bot.set_group({'group': '  Тест-01 '})
        self.assertEqual(bot.GROUP, 'Тест-01')


class FileNotes(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for obj in (patch('bot.HOME',Path(d.name)),patch('bot.telegram')):
            obj.start()
            self.addCleanup(obj.stop)
        self.rows=bot.parse(page(a+b))
        bot.store_data('debts',self.rows)
        self.cfg={'chat':7,'token':'test'}
        self.act('notes')
        self.key=next(iter(self.rows))
        self.edit='edit:'+bot.read_data('ids',{})[self.key]

    def act(self,action,ts=100,**data):
        msg={'chat':{'id':7,'type':'private'},'from':{'id':7},**data}
        e={'message':msg}
        if action in ('attach','input'):
            self.assertEqual(bot.command(e,7),action)
            self.assertIsNone(bot.command(e,8))
        else:
            e={'callback_query':{'message':msg,'from':{'id':7},'data':action}}
            self.assertEqual(bot.command(e,7),action)
            self.assertIsNone(bot.command(e,8))
        bot.handle(self.cfg,action,e,700,ts)

    def test_multiple_and_archive(self):
        self.act(self.edit)
        self.act('input',text='Моя заметка')
        for _ in range(2):
            self.act('attach',document={'file_id':'pdf','file_name':'План.pdf'},caption='Глава 2',message_id=1)
        self.act('attach',photo=[{'file_id':'small'},{'file_id':'large'}],message_id=2)
        files=bot.read_data('attachments',{})
        self.assertEqual(list(files),[self.key])
        doc,pic=files[self.key]
        self.assertEqual(bot.read_data('notes',{})[self.key],'Моя заметка')
        self.act('open:'+doc)
        self.assertEqual(bot.telegram.call_args.args[1],'sendDocument')
        self.assertEqual(bot.telegram.call_args.kwargs['caption'],'Глава 2')
        self.act('clear:'+self.edit.split(':')[1])
        self.assertEqual(len(bot.read_data('attachments',{})[self.key]),2)
        bot.store_data('debts',{})
        self.act('notes')
        self.act(self.edit)
        self.act('open:'+pic)
        self.assertEqual(bot.telegram.call_args.kwargs['photo'],'large')
        self.act('remove:'+doc)
        self.assertIn(doc,bot.read_data('attachments',{})[self.key])
        self.act('drop:'+doc)
        self.assertEqual(list(bot.read_data('attachments',{})[self.key]),[pic])

    def test_timeout_and_cancel(self):
        self.act(self.edit)
        self.act('attach',ts=710,voice={'file_id':'a'})
        self.act(self.edit)
        self.act('cancel')
        self.act('attach',video={'file_id':'b'})
        self.assertEqual(bot.read_data('attachments',{}),{})

    def test_pages(self):
        self.act(self.edit)
        for i in range(8):
            self.act('attach',document={'file_id':str(i)},message_id=i+1)
        self.act('page:'+self.edit.split(':')[1]+':1')
        self.assertIn('Вложения: 8',bot.telegram.call_args.kwargs['text'])

class FullSchedule(unittest.TestCase):
    def test_published_dates_outside_two_weeks(self):
        now=bot.datetime(2026,12,23,9,tzinfo=bot.LOCAL)
        lesson={'group':'Тест-21','nameOfLesson':'Алгебра','room':'101','teacher':'Тестов А Б'}
        data={'weeks':{str(w):{'days':[{'day':0,'lessons':[[lesson]]}]} for w in (12,16,20)}}
        with patch.object(bot,'GROUP','Тест-21'):
            cal=bot.group_data(lambda *args,**kwargs:data,17,now)
            cal['asof']=now.timestamp()
            self.assertEqual(len(cal['group']),3)
            text=bot.full_schedule(cal,now.timestamp())
            self.assertEqual(text.count('Алгебра'),3)
            self.assertIn('21.12.2026',text)
            self.assertEqual(bot.BUTTONS['🗓 Общее расписание'],'schedule')

class WeeklySchedule(unittest.TestCase):
    def test_week_navigation(self):
        ts=bot.datetime(2026,12,23,9,tzinfo=bot.LOCAL).timestamp()
        cal={'asof':ts,'all_group':True,'days':['2026-12-21','2026-12-22','2026-12-28'],
             'group':[[int(ts)-2*86400,'101','Алгебра','Иванов'],[int(ts)+5*86400,'202','Физика','Петров']]}
        with patch.object(bot,'reply') as reply:
            bot.show_week({},cal,'week',ts)
            self.assertIn('Алгебра',reply.call_args.args[1])
            self.assertNotIn('Физика',reply.call_args.args[1])
            self.assertIn('Свободный день',reply.call_args.args[1])
            self.assertIn('Расписание ещё не опубликовано',reply.call_args.args[1])
            self.assertIn('week:2026-12-28',str(reply.call_args.args[2]))
            bot.show_week({},cal,'week:2026-12-28',ts)
            self.assertIn('Физика',reply.call_args.args[1])
            self.assertNotIn('Алгебра',reply.call_args.args[1])
            bot.show_week({},cal,'weeks',ts)
            self.assertIn('week:2026-12-21',str(reply.call_args.args[2]))
            bot.show_week({},cal,'week:2026-02-31',ts)
            self.assertIn('Неделя недоступна',reply.call_args.args[1])
        self.assertEqual(bot.BUTTONS['📆 На неделю'],'week')
        cb={'callback_query':{'data':'week:2026-12-28','message':{'chat':{'type':'private','id':10}},'from':{'id':10}}}
        self.assertEqual(bot.command(cb,10),'week:2026-12-28')
        self.assertIsNone(bot.command(cb,11))
