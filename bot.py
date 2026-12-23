import getpass
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

URL = 'https://lk.ulstu.ru/?q=service&s=grades'
HOME = Path(os.environ.get('BOT_DATA', '~/.ulstu-bot')).expanduser()
CONFIG = HOME / 'config.json'
STATE = HOME / 'debts.json'
LOCK = HOME / 'login-failed'


class Problem(Exception):
    pass


def save(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
    tmp.replace(path)


def clean(s):
    return ' '.join(s.split())


def label(tag):
    return clean(tag.get_text(' ', strip=True))


class Results(dict):
    """Only debts are persisted. Coverage describes the current scan."""
    semesters = ()


def semester_panes(doc):
    panes = {}
    for tab in doc.select('a,button,[role=tab]'):
        match = re.fullmatch(r'(\d+)\s*семестр', label(tab), re.I)
        if not match:
            continue
        sem = int(match[1])
        target = tab.get('data-target') or tab.get('data-bs-target') or tab.get('href','')
        ident = target.partition('#')[2] or tab.get('aria-controls')
        pane = doc.find(id=ident) if ident else None
        if not pane or (sem in panes and panes[sem] is not pane):
            raise Problem(f'Не удалось открыть {sem} семестр. Прошлый список сохранён.')
        panes[sem] = pane
    if not panes or sorted(panes) != list(range(1,max(panes)+1)):
        raise Problem('Не все вкладки семестров доступны. Прошлый список сохранён.')
    return panes


def parse(doc):
    rows = Results(parse_debts(doc))
    panes = semester_panes(doc)
    rows.semesters = tuple(sorted(panes))
    attempts = {}
    for sem, pane in sorted(panes.items()):
        error = Problem(f'Не удалось прочитать {sem} семестр. Прошлый список сохранён.')
        cards = pane.select('li.list-group-item')
        if not cards:
            if label(pane).casefold().rstrip('.') in ('нет данных','данные отсутствуют','нет записей'):
                continue
            raise error
        for card in cards:
            title = card.find('h5')
            if not title or not title.select_one('.badge'):
                raise error
            badges = title.select('.badge')
            name = clean(' '.join(t for t in title.stripped_strings if t not in [label(b) for b in badges]))
            fields = {}
            for line in card.select('.row'):
                cells = line.find_all(recursive=False)
                if len(cells)==2:
                    fields[label(cells[0]).rstrip(':').casefold()] = label(cells[1])
            kind = fields.get('итоговое испытание','')
            teacher = fields.get('преподаватель') or 'не указан в ЛК'
            if not name or not kind or len(name)>300 or len(kind)>120 or len(teacher)>220:
                raise error
            key = f'{name} · {sem} сем. · {kind}'
            tags = [label(b).casefold().replace('ё','е') for b in badges]
            if 'предварительно' in tags or 'не выставлено' in tags:
                continue
            results = [(b,t) for b,t in zip(badges,tags) if t!='перезачет / пересдача']
            if len(results)!=1:
                raise error
            badge, grade = results[0]
            failed = ('badge-danger' in badge.get('class',[]) or
                      grade in {'неявка','не явился','не явилась','не зачтено','незачтено',
                                'неудовлетворительно','не допущен','недопуск','2'})
            if not failed and grade not in {'зачтено','отлично','хорошо','удовлетворительно','3','4','5','зачет'}:
                raise error
            try:
                date = datetime.strptime(fields.get('дата',''),'%d.%m.%Y')
            except ValueError:
                date = datetime.min
            rank = (date,'перезачет / пересдача' in tags,not failed)
            value = f'{key} — {label(badge)}\nПреподаватель: {teacher}'
            k = key.casefold()
            if k not in attempts or rank>attempts[k][0]:
                attempts[k] = (rank,failed,value)
    rows.grades={k:v.splitlines()[0].rsplit(' — ',1)[-1] for k,(_,failed,v) in attempts.items() if not failed}
    for k,(_,failed,value) in attempts.items():
        if failed and (k not in rows or rows[k].endswith('Преподаватель: не указан в ЛК')):
            rows[k] = value
    return rows


def parse_debts(doc):
    error = Problem('Не удалось распознать вкладку задолженностей. Прошлый список сохранён.')
    panes = []
    for tab in doc.select('a,button,[role=tab]'):
        if not re.fullmatch(r'Задолженность(?:\s*\(?\d+\)?)?', label(tab), re.I):
            continue
        target = tab.get('data-target') or tab.get('data-bs-target') or tab.get('href','')
        ident = target.partition('#')[2] or tab.get('aria-controls')
        pane = doc.find(id=ident) if ident else None
        if pane and all(pane is not p for p in panes):
            panes.append(pane)
    if len(panes) != 1:
        raise error
    pane = panes[0]
    if re.fullmatch(r'(?:академических )?задолженностей нет|нет (?:академических )?задолженностей|задолженности отсутствуют|задолженность отсутствует', label(pane).lower().rstrip('.!')):
        return {}
    rows = {}
    markers = pane.find_all(string=re.compile(r'^\s*Семестр\s*:\s*$', re.I))
    if not markers or len(markers) != len(re.findall(r'Семестр\s*:',label(pane),re.I)):
        raise error
    for marker in markers:
        for card in marker.parents:
            body = label(card)
            if len(re.findall(r'Семестр\s*:', body, re.I)) > 1:
                break
            match = re.search(r'Семестр\s*:\s*(\d+)\s+Итоговое испытание\s*:\s*(.+?)\s+Дата\s*:', body, re.I)
            badge = card.select_one('.badge,.label,.bg-danger,.text-danger,.alert-danger,[class*=danger]')
            if match and badge and 'Преподаватель' in body:
                status = label(badge)
                name = body[:match.start()].replace(status,'',1).strip()
                if not name or not status or len(name)>300 or len(status)>100:
                    raise error
                sem, kind = match.groups()
                key = f'{name} · {sem} сем. · {kind}'
                if key.casefold() in rows or len(kind)>120:
                    raise error
                field = re.search(r'Преподаватель\s*:\s*(.*)$',body,re.I)
                teacher = field.group(1).strip() if field else ''
                if teacher in ('','—','-') or len(teacher)>220:
                    teacher = 'не указан в ЛК'
                rows[key.casefold()] = f'{key} — {status}\nПреподаватель: {teacher}'
                break
            if card is pane:
                break
        else:
            raise error
    if len(rows) != len(markers):
        raise error
    return rows


def visit(session, url, data=None):
    for _ in range(7):
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc != 'lk.ulstu.ru':
            raise Problem('ЛК изменил адрес входа. Проверка остановлена.')
        res = session.request('POST' if data else 'GET',url,data=data,timeout=25,allow_redirects=False)
        if res.is_redirect:
            url = urljoin(url,res.headers['Location'])
            if res.status_code not in (307,308):
                data = None
            continue
        res.raise_for_status()
        return res.url, BeautifulSoup(res.content,'html.parser',from_encoding='utf-8')
    raise Problem('Слишком много перенаправлений в ЛК.')


def fetch(cfg, old):
    if LOCK.exists():
        raise Problem('Вход приостановлен. Проверьте доступ и повторите настройку.')
    with requests.Session() as session:
        url, doc = visit(session,URL)
        form = doc.select_one('form:has(input[name=login]):has(input[name=password])')
        if not form or form.get('method','').lower() != 'post':
            raise Problem('Форма входа изменилась.')
        data = {x['name']: x.get('value','') for x in form.select('input[type=hidden][name]')}
        data.update(login=cfg['login'],password=cfg['password'])
        _, doc = visit(session,urljoin(url,form.get('action') or url),data)
        if doc.select_one('input[type=password]'):
            LOCK.touch()
            raise Problem('ЛК не подтвердил вход. Повторные попытки приостановлены до перенастройки.')
        if 'Задолженность' not in label(doc):
            _, doc = visit(session,URL)
        current = parse(doc)
        if old and any(int(m[1]) not in current.semesters for k in old
                       if (m:=re.search(r' · (\d+) сем\. · ',k))):
            raise Problem('Пропала вкладка семестра с долгами. Прошлый список сохранён.')
        if old and old.keys() - current.keys():
            time.sleep(4)
            if parse(visit(session,URL)[1]) != current:
                raise Problem('При повторной проверке списки различаются. Прошлый список сохранён.')
        lookup_rooms(session,current)
        return current


from html import escape
from datetime import datetime, timedelta, timezone


from urllib.parse import quote

TIME_SITE = 'https://time.ulstu.ru'
LOCAL = timezone(timedelta(hours=4))
# Slot order from timetable-main.vue. The calendar uses zero-based week keys.
SLOTS = ('08:30','10:00','11:30','13:30','15:00','16:30','18:00','19:30')


def timetable_api(session):
    url = TIME_SITE+'/timetable'
    for _ in range(8):
        parts = urlsplit(url)
        if parts.scheme!='https' or parts.netloc not in ('time.ulstu.ru','lk.ulstu.ru'):
            raise ValueError('Адрес расписания изменился')
        res=session.get(url,timeout=6,allow_redirects=False)
        if not res.is_redirect:
            res.raise_for_status()
            if parts.netloc!='time.ulstu.ru':
                raise ValueError('Расписание недоступно')
            break
        url=urljoin(url,res.headers['Location'])
    else:
        raise ValueError('Ошибка входа в расписание')

    def request(endpoint,**params):
        res=session.get(TIME_SITE+'/api/1.0/'+endpoint,params=params,
                        timeout=6,allow_redirects=False)
        res.raise_for_status()
        data=res.json()
        if data.get('error'):
            raise ValueError('Ошибка расписания')
        return data['response']
    return request


def initials(name):
    parts = re.findall(r'[а-яa-z]+(?:-[а-яa-z]+)*',name.casefold().replace('ё','е'))
    if len(parts) not in (2,3) or parts[0]=='не':
        return None
    return (parts[0],*(p[0] for p in parts[1:]))


def next_class(data,week,now,teacher):
    if week<1:
        return 'Нет данных о текущей учебной неделе'
    monday = now.date()-timedelta(days=now.weekday())
    slots = {}
    for number,table in data['weeks'].items():
        for day in table['days']:
            date = monday+timedelta(days=7*(int(number)-week+1)+int(day['day']))
            if date<now.date():
                continue
            for index,lessons in enumerate(day['lessons']):
                if not lessons:
                    continue
                start = datetime.combine(date,datetime.strptime(SLOTS[index],'%H:%M').time(),LOCAL)
                if start+timedelta(minutes=80)<=now:
                    continue
                for event in lessons:
                    if initials(event.get('teacher') or '') != initials(teacher):
                        continue
                    rooms=slots.setdefault(start,set())
                    room=clean(event.get('room') or '')
                    if room and room not in ('—','-'):
                        rooms.add(room[:80])
    if not slots:
        return 'Предстоящих занятий в расписании нет'
    start=min(slots)
    rooms=sorted(slots[start])
    where='ауд. '+', '.join(rooms) if rooms else 'аудитория не указана'
    when='Сейчас по расписанию' if start<=now else 'Ближайшая пара'
    return f'{when} · {start:%d.%m, %H:%M}–{start+timedelta(minutes=80):%H:%M} · {where}'


def events_for(data,week,now,teacher=None):
    if week<1:
        raise ValueError('Неизвестна учебная неделя')
    monday=now.date()-timedelta(days=now.weekday())
    events=[]
    for number,table in data['weeks'].items():
        for day in table['days']:
            date=monday+timedelta(days=7*(int(number)-week+1)+int(day['day']))
            if teacher and not now.date()<=date<=now.date()+timedelta(days=14):
                continue
            for index,lessons in enumerate(day['lessons']):
                if not lessons:
                    continue
                start=datetime.combine(date,datetime.strptime(SLOTS[index],'%H:%M').time(),LOCAL)
                for entry in lessons:
                    if teacher and initials(entry.get('teacher') or '')!=initials(teacher):
                        continue
                    if not teacher and clean(entry.get('group') or '').casefold()!=GROUP.casefold():
                        raise ValueError('Другая группа')
                    events.append([int(start.timestamp()),(entry.get('room') or 'не указана')[:70],
                                   (entry.get('nameOfLesson') or 'Занятие')[:180],(entry.get('teacher') or '')[:90]])
    return sorted(events)


def local(ts):
    return datetime.fromtimestamp(ts,LOCAL)


def period(ts):
    return f'{local(ts):%H:%M}–{local(ts+4800):%H:%M}'


def group_data(api,week,now):
    if not GROUP:
        raise ValueError('Группа не задана')
    data=api('timetable',filter=GROUP)
    days=[]
    monday=now.date()-timedelta(days=now.weekday())
    for number,table in data['weeks'].items():
        for day in table['days']:
            days.append(str(monday+timedelta(days=7*(int(number)-week+1)+int(day['day']))))
    return {'days':sorted(set(days)),'group':events_for(data,week,now),'all_group':True}


def calendar_for(rows):
    cal=getattr(rows,'calendar',{'staff':{},'days':[],'group':[],'asof':0})
    courses={}
    for record in rows.values():
        teacher=record.partition('\nПреподаватель: ')[2]
        courses.setdefault(teacher,[]).append(record.split(' — ')[0])
    cal['courses']=courses
    return cal


def full_schedule(cal, ts):
    lines = [f'🗓 Общее расписание · {GROUP}']
    if not cal.get('all_group') or not cal.get('asof'):
        return lines[0] + '\nНажми «Проверить сейчас», чтобы загрузить полное расписание.'
    lines.append(f"Обновлено {local(cal['asof']):%d.%m в %H:%M} · Ульяновск")
    if ts-cal['asof'] > 6*3600:
        lines.append('Данные устарели. Для обновления нажми «Проверить сейчас».')
    days = cal.get('days', [])
    if days:
        lines.append(f"Опубликованный период {min(days)} — {max(days)}")
    by_day = {}
    for lesson in sorted(cal.get('group', [])):
        by_day.setdefault(local(lesson[0]).date(), []).append(lesson)
    if not by_day:
        lines.append('В опубликованном расписании занятий нет.')
    weekdays = ('Понедельник','Вторник','Среда','Четверг','Пятница','Суббота','Воскресенье')
    for day, lessons in by_day.items():
        lines.append(f'\n📅 {weekdays[day.weekday()]}, {day:%d.%m.%Y}')
        for start, room, name, prof in lessons:
            lines.append(f'{period(start)} · ауд. {room}\n{name}'+(f'\n{prof}' if prof else ''))
    return '\n'.join(lines)


def monday_of(day):
    return day - timedelta(days=day.weekday())


def published_weeks(cal):
    return sorted({monday_of(datetime.strptime(day, '%Y-%m-%d').date())
                   for day in cal.get('days', [])})


def week_label(monday):
    return f'{monday:%d.%m}–{monday+timedelta(days=6):%d.%m.%Y}'


def show_week(cfg, cal, action, ts):
    weeks = published_weeks(cal)
    today = local(ts).date()
    current = monday_of(today)
    valid = cal.get('all_group') and cal.get('asof')
    base_buttons = [('🗓 Всё расписание','schedule'),('🔄 Обновить','check')]
    if not valid:
        return reply(cfg,'Расписание ещё не загружено. Нажми «Проверить сейчас».',
                     keyboard(base_buttons,BACK))

    if action=='weeks':
        lines = []
        for week in weeks:
            mark = '✅ ' if week==current else ''
            lines.append((mark+week_label(week), f'week:{week}'))
        buttons = [lines[i:i+2] for i in range(0,len(lines),2)]
        return reply(cfg,'📅 Выбери опубликованную неделю расписания.',
                     keyboard(*buttons,[('Текущая неделя','week')],base_buttons,BACK))

    if action=='week':
        monday = current
    else:
        try:
            monday = datetime.strptime(action.split(':',1)[1],'%Y-%m-%d').date()
        except ValueError:
            return reply(cfg,'Неделя недоступна.',keyboard([('Выбрать неделю','weeks')],BACK))
        if monday.weekday()!=0 or monday not in weeks:
            return reply(cfg,'Неделя недоступна.',keyboard([('Выбрать неделю','weeks')],BACK))

    sunday = monday + timedelta(days=6)
    lines = [f'📅 {GROUP} · {week_label(monday)}']
    lines.append(f"Обновлено {local(cal['asof']):%d.%m в %H:%M} · Ульяновск")
    if ts-cal['asof'] > 6*3600:
        lines.append('Данные устарели. Нажми «Обновить».')
    covered = set(cal.get('days', []))
    per_day = {}
    for lesson in sorted(cal.get('group', [])):
        day = local(lesson[0]).date()
        if monday <= day <= sunday:
            per_day.setdefault(day, []).append(lesson)
    weekdays = ('Понедельник','Вторник','Среда','Четверг','Пятница','Суббота','Воскресенье')
    for index,name in enumerate(weekdays):
        day = monday + timedelta(days=index)
        lines.append(f'\n{name}, {day:%d.%m}')
        if str(day) not in covered:
            lines.append('Расписание ещё не опубликовано.')
        elif day not in per_day:
            lines.append('Свободный день.')
        else:
            for start,room,subject,prof in per_day[day]:
                lines.append(f'{period(start)} · ауд. {room}\n{subject}'+(f'\n{prof}' if prof else ''))
    previous = [w for w in weeks if w<monday]
    following = [w for w in weeks if w>monday]
    navigation = []
    if previous:
        navigation.append(('← Предыдущая',f'week:{previous[-1]}'))
    if following:
        navigation.append(('Следующая →',f'week:{following[0]}'))
    buttons = ([navigation] if navigation else []) + [[('📅 Выбрать неделю','weeks')],base_buttons,BACK]
    return reply(cfg,'\n'.join(lines),keyboard(*buttons))


def calendar_view(cal,action,ts):
    date=(local(ts)+timedelta(days=int(action in ('tomorrow','plan')))).date()
    title={'today':'📅 '+GROUP,'tomorrow':'📅 '+GROUP,'plan':'🎯 План на завтра','teachers':'👨‍🏫 Преподаватели'}[action]
    lines=[f'{title} · {date:%d.%m}']
    if not cal.get('asof') or ts-cal['asof']>6*3600:
        return lines[0]+'\nНет свежих данных. Нажми «Проверить сейчас».'
    lines.append(f"По Ульяновску · обновлено {local(cal['asof']):%d.%m в %H:%M}")
    covered=str(date) in cal['days']
    classes=[item for item in cal['group'] if local(item[0]).date()==date]
    if action in ('today','tomorrow'):
        if not covered:
            lines.append('На эту дату расписание группы недоступно.')
        elif not classes:
            lines.append('В расписании группы занятий нет.')
        for start,room,name,prof in classes:
            lines.append(f'\n{period(start)} · ауд. {room}\n{name}\n{prof}')
        return '\n'.join(lines)
    if not cal['staff']:
        lines.append('Нет преподавателей по долгам с доступным расписанием.')
    for name,events in cal['staff'].items():
        lines.append('\n'+name)
        lines.extend(cal.get('courses',{}).get(name,[]))
        if events is None:
            lines.append('Не удалось получить расписание.')
            continue
        slots={}
        for start,room,_,_ in events:
            if action=='plan' and local(start).date()!=date:
                continue
            if start+4800>ts:
                slots.setdefault(start,set()).add(room)
        if not slots:
            lines.append('На завтра занятий не найдено.' if action=='plan' else 'Предстоящих занятий не найдено.')
        for start,rooms in list(slots.items())[:2 if action=='teachers' else 8]:
            if action=='teachers':
                prefix='Сейчас' if start<=ts else f'{local(start):%d.%m}'
            elif not covered:
                prefix='⚪ Нет данных группы'
            elif any(x[0]<start+4800 and start<x[0]+4800 for x in classes):
                prefix='🔴 У группы пара'
            else:
                prefix='🟢 Окно у группы'
            lines.append(f"{prefix} · {period(start)} · ауд. {', '.join(sorted(rooms))}")
    lines.append('\nУказаны занятия преподавателей. Время приёма лучше согласовать отдельно.')
    return '\n'.join(lines)


def lookup_rooms(session,rows):
    now=datetime.now(LOCAL)
    cal=rows.calendar={'asof':int(now.timestamp()),'staff':{},'group':[],'days':[]}
    rows.rooms={}
    unavailable=('Расписание временно недоступно','')
    try:
        api=timetable_api(session)
        week=int(api('current-week'))
    except Exception:
        rows.rooms=dict.fromkeys(rows,unavailable)
        cal['asof']=0
        return
    try:
        cal.update(group_data(api,week,now))
    except Exception:
        pass
    cache={}
    for key,value in rows.items():
        name=value.partition('\nПреподаватель: ')[2].strip()
        ident=initials(name)
        if not ident:
            rows.rooms[key]=('Не удалось определить ФИО преподавателя','')
            continue
        if name not in cache:
            cal['staff'][name]=None
            try:
                options=api('autocomplete',value=name.split()[0])['teachers']
                matches=[n for n in options if initials(n)==ident]
                if len(matches)!=1:
                    cache[name]=('Нет однозначного совпадения по ФИО','')
                else:
                    teacher=matches[0]
                    data=api('timetable',filter=teacher)
                    cal['staff'][name]=events_for(data,week,now,teacher)
                    info=next_class(data,week,now,teacher)
                    cache[name]=(info,TIME_SITE+'/timetable?filter='+quote(teacher,safe=''))
            except Exception:
                cache[name]=unavailable
        rows.rooms[key]=cache[name]


def room_line(rows,key,rich=False):
    entry=getattr(rows,'rooms',{}).get(key)
    if not entry:
        return ''
    text,url=entry
    if rich:
        text=escape(text,quote=False)
        if url:
            text+=f' · <a href="{escape(url)}">Расписание</a>'
    return '\n📍 '+text


class Report(list):
    """Plain lines for terminal previews, formatted blocks for Telegram."""
    def __init__(self):
        super().__init__()
        self.blocks = []

    def add(self, plain, rich=None):
        self.append(plain)
        self.blocks.append(rich if rich is not None else escape(plain, quote=False))


def summary(old, now):
    report = Report()
    stamp = datetime.now(timezone(timedelta(hours=4))).strftime('%d.%m · %H:%M')
    title = f'🦉 УлГТУ  ·  Долгов: {len(now)}'
    if getattr(now,'semesters',None):
        title += '\nСеместры: '+', '.join(map(str,now.semesters))
    report.add(title, f'<b>{title}</b>\n<i>{stamp}  ·  Ульяновск</i>')
    if old is None:
        report.add('Первая проверка. Изменения покажу со следующей сводки.')
    elif now.keys() == old.keys():
        report.add('Список долгов не изменился.')
    else:
        for title, a, b in [('🆕 Появились',now,old),('✅ Закрыты',old,now)]:
            keys = sorted(a.keys()-b.keys())
            if not keys:
                continue
            heading = f'{title}  ·  {len(keys)}'
            for i,k in enumerate(keys):
                record, _, teacher = a[k].partition('\n')
                item = '• '+record.rpartition(' — ')[0]+'\n'+(teacher or 'Преподаватель: нет данных за прошлую проверку')
                if a is old:
                    item+='\nОценка: '+getattr(now,'grades',{}).get(k,'пока не найдена в ЛК')
                prefix = f'\n<b>{heading}</b>\n' if not i else ''
                report.add(('\n'+heading+'\n' if not i else '')+item+room_line(a,k),
                           prefix+escape(item,quote=False)+room_line(a,k,True))
    if not now:
        report.add('\n🎉 В личном кабинете нет долгов!')
    else:
        for i,(k,item) in enumerate(now.items(),1):
            record, _, teacher = item.partition('\n')
            teacher = teacher or 'Преподаватель: нет данных за прошлую проверку'
            course,_,status = record.rpartition(' — ')
            name, sem, kind = course.rsplit(' · ',2)
            detail = f'{sem}  ·  {kind}  ·  {status}'
            header = '\n<b>📚 Осталось сдать</b>' if i==1 else ''
            report.add(('\nОсталось сдать\n' if i==1 else '')+f'{i}. {item}'+room_line(now,k),
                       header+f'\n<b>{i}. {escape(name,quote=False)}</b>\n{escape(teacher,quote=False)}\n<i>{escape(detail,quote=False)}</i>'+room_line(now,k,True))
    if old and old.keys()-now.keys():
        report.add('\n✅ Закрытые долги исчезли из списка ЛК. Оценки можно проверить по кнопке ниже.')
    return report


def telegram(token, method, **params):
    r = requests.post(f'https://api.telegram.org/bot{token}/{method}',json=params,timeout=35,allow_redirects=False)
    if r.status_code != 200 or not r.json()['ok']:
        raise Problem('Ошибка Telegram. Проверьте токен и доступность бота.')
    return r.json()['result']


def send(cfg, lines):
    report = isinstance(lines, Report)
    chunks = []
    msg = ''
    for block in (lines.blocks if report else lines):
        if msg and len(msg)+len(block)+1 > 3500:
            chunks.append(msg)
            msg = ''
        msg = msg+'\n'+block if msg else block
    chunks.append(msg)
    for i,chunk in enumerate(chunks):
        options = {}
        if report:
            options['parse_mode'] = 'HTML'
            options['link_preview_options'] = {'is_disabled': True}
            if i == len(chunks)-1:
                options['reply_markup'] = KEYBOARD
        if i:
            time.sleep(1)
        telegram(cfg['token'],'sendMessage',chat_id=cfg['chat'],text=chunk,**options)


def set_group(cfg):
    global GROUP
    GROUP = clean(cfg.get('group',''))
    if not GROUP or len(GROUP)>64:
        raise Problem('Укажите группу из расписания УлГТУ при настройке.')


def setup():
    cfg = dict(login=input('Логин УлГТУ: ').strip(),password=getpass.getpass('Пароль УлГТУ: '))
    if not cfg['login'] or not cfg['password']:
        raise Problem('Заполните логин и пароль.')
    cfg['group']=input('Группа как в расписании УлГТУ: ').strip()
    set_group(cfg)
    LOCK.unlink(missing_ok=True)
    current = fetch(cfg,None)
    print(*summary(None,current),sep='\n')
    if input('Список совпадает с ЛК? Введите да: ').strip().lower() != 'да':
        raise Problem('Настройка отменена.')
    token = getpass.getpass('Токен нового бота от @BotFather: ').strip()
    username = telegram(token,'getMe')['username']
    code = secrets.token_hex(8)
    print(f'Откройте https://t.me/{username} и отправьте в личный чат бота код {code} в течение 3 минут.')
    deadline = time.monotonic()+180
    offset = 0
    while time.monotonic()<deadline:
        for event in telegram(token,'getUpdates',offset=offset,timeout=10):
            offset = event['update_id']+1
            msg = event.get('message',{})
            if msg.get('text')==code and msg['chat']['type']=='private':
                cfg.update(token=token,chat=msg['chat']['id'])
                send(cfg,summary(None,current))
                save(CONFIG,cfg)
                save(STATE,current)
                save(SCHEDULE,time.time()+INTERVAL)
                save(OFFSET,offset)
                store_data('calendar',calendar_for(current))
                history_update(None,current,time.time())
                register(cfg)
                reply(cfg,'🦉 Меню доступно под полем ввода.',BOTTOM)
                print('Первая сводка отправлена. Настройка завершена.')
                return
    raise Problem('Код не получен. Запустите настройку снова.')


def check(started=None):
    if started is None:
        started = time.time()
    cfg = json.loads(CONFIG.read_text(encoding='utf8'))
    try:
        old = json.loads(STATE.read_text(encoding='utf8')) if STATE.exists() else None
        now = fetch(cfg,old)
    except Exception as exc:
        reason = str(exc) if isinstance(exc,Problem) else 'Ошибка соединения или чтения данных.'
        send(cfg,['⚠️ УлГТУ · Сводка недоступна.',reason])
        raise
    report = summary(old,now)
    report.add('\n'+next_text(started+INTERVAL))
    send(cfg,report)
    history_update(old,now,started)
    store_data('calendar',calendar_for(now))
    save(STATE,now)
    save(SCHEDULE,started+INTERVAL)

INTERVAL = 10800
SCHEDULE = HOME / 'next.json'
OFFSET = HOME / 'offset.json'
KEYBOARD = {'inline_keyboard':[
    [{'text':'🔄 Проверить сейчас','callback_data':'check'}],
    [{'text':'Открыть оценки в ЛК ↗','url':URL}]]}


def next_text(due):
    stamp = local(effective_due(due,options()))
    return f'🕒 Следующая проверка {stamp:%d.%m в %H:%M} · Ульяновск'


GROUP = ''
OPTIONS = {'plan':True,'alerts':True,'quiet':False,'recovery':True}
COMMANDS = {
    'menu':'Главное меню','debts':'Мои долги','check':'Проверить сейчас',
    'next':'Следующая проверка','teachers':'Где преподаватели',
    'plan':'План на завтра','today':'Расписание на сегодня','tomorrow':'Расписание на завтра',
    'schedule':'Общее расписание группы','week':'Расписание на неделю','weeks':'Выбор недели',
    'stats':'Статистика','notes':'Заметки и файлы','settings':'Настройки','cancel':'Отменить ввод заметки'
}


def read_data(name,default):
    path=HOME/(name+'.json')
    return json.loads(path.read_text()) if path.exists() else default


def store_data(name,value):
    save(HOME/(name+'.json'),value)


def keyboard(*lines):
    return {'inline_keyboard':[[dict(text=label,callback_data=action)
                                for label,action in line] for line in lines]}


MAIN=keyboard([('📚 Мои долги','debts'),('🔄 Проверить сейчас','check')],
              [('👨‍🏫 Преподаватели','teachers'),('🎯 План на завтра','plan')],
              [('📅 Сегодня','today'),('🗓 Завтра','tomorrow')],
              [('🗓 Общее расписание','schedule'),('📆 На неделю','week')],
              [('📝 Заметки','notes'),('📊 Статистика','stats')],
              [('🕒 Таймер','next'),('⚙️ Настройки','settings')])
BOTTOM = {
    'keyboard': [[{'text':b['text']} for b in row] for row in MAIN['inline_keyboard']],
    'is_persistent': True, 'resize_keyboard': True, 'one_time_keyboard': False,
    'input_field_placeholder': 'Выбери действие или напиши заметку'
}
BUTTONS = {b['text'].replace('️',''):b['callback_data']
           for row in MAIN['inline_keyboard'] for b in row}
BACK=[('‹ Главное меню','menu')]
KEYBOARD['inline_keyboard'].insert(1,keyboard(BACK)['inline_keyboard'][0])


def register(cfg):
    scope={'type':'chat','chat_id':cfg['chat']}
    commands=[{'command':k,'description':v} for k,v in COMMANDS.items()]
    telegram(cfg['token'],'setMyCommands',scope=scope,commands=commands)
    return telegram(cfg['token'],'getMyCommands',scope=scope)==commands


def reply(cfg,text,buttons=None):
    if buttons is None:
        buttons=keyboard(BACK)
    pieces=[]
    for line in text.splitlines():
        if not pieces or len(pieces[-1])+len(line)>3200:
            pieces.append(line)
        else:
            pieces[-1]+='\n'+line
    for i,chunk in enumerate(pieces):
        if i:
            time.sleep(1)
        if chunk.strip():
            opts={'reply_markup':buttons} if i==len(pieces)-1 else {}
            telegram(cfg['token'],'sendMessage',chat_id=cfg['chat'],text=chunk,**opts)


def command(event, owner):
    cb=event.get('callback_query')
    msg=(cb or event).get('message',{})
    chat=msg.get('chat',{})
    if chat.get('type')!='private' or chat.get('id')!=owner or (cb or msg).get('from',{}).get('id')!=owner:
        return None
    if cb:
        action=cb.get('data','')
        if action in COMMANDS or re.fullmatch(r'(edit|clear|open|remove|drop):[a-f0-9]{16}|page:[a-f0-9]{16}:[0-9]{1,6}|toggle:(plan|alerts|quiet|recovery)|week:[0-9]{4}-[0-9]{2}-[0-9]{2}',action):
            return action
        return None
    if any(msg.get(kind) for kind in MEDIA):
        return 'attach'
    text=msg.get('text','').strip()
    if not text:
        return None
    button=BUTTONS.get(text.replace('️',''))
    if button:
        return button
    if text.startswith('/'):
        key=text.split()[0].split('@')[0][1:].lower()
        return key if key in COMMANDS else 'menu'
    return 'input'


def options():
    return {**OPTIONS,**read_data('options',{})}


def settings(cfg,action):
    prefs=options()
    if action.startswith('toggle:'):
        k=action.split(':')[1]
        prefs[k]=not prefs[k]
        store_data('options',prefs)
    labels=['План на завтра в 20:00','Напоминания за 30 минут','Ночной режим 23:00–08:00','Сообщать о восстановлении']
    lines=[[(('✅ ' if prefs[k] else '◻️ ')+label,'toggle:'+k)] for k,label in zip(OPTIONS,labels)]
    reply(cfg,'⚙️ Настройки · Ульяновск\nНажми на строку для переключения. Ночью автоматическая сводка откладывается до утра. Ручные команды доступны всегда.',keyboard(*lines,BACK))


def history_update(old,rows,ts):
    history=read_data('history',{'since':ts,'events':[]})
    if old is not None:
        for label,first,second in [('new',rows,old),('closed',old,rows)]:
            for k in sorted(first.keys()-second.keys()):
                history['events'].append([ts,label,first[k].split(' — ')[0],getattr(rows,'grades',{}).get(k,'')])
    store_data('history',history)


def statistics(rows,ts):
    h=read_data('history',{'since':ts,'events':[]})
    period=local(ts).strftime('%m.%Y')
    month=[e for e in h['events'] if local(e[0]).strftime('%m.%Y')==period]
    closed=sum(e[1]=='closed' for e in month)
    lines=[f'📊 {period} · учёт с {local(h["since"]):%d.%m.%Y}',
           f'Осталось: {len(rows)}\nПоявилось: {len(month)-closed}\nЗакрыто: {closed}']
    for at,kind,course,grade in reversed(month[-15:]):
        lines.append(('✅' if kind=='closed' else '🆕')+f' {local(at):%d.%m} · {course}'+(' · '+grade if grade else ''))
    return '\n'.join(lines)


MEDIA = {'document':('sendDocument','Документ'), 'photo':('sendPhoto','Фото'),
         'video':('sendVideo','Видео'), 'audio':('sendAudio','Аудио'),
         'voice':('sendVoice','Голосовое'), 'animation':('sendAnimation','Анимация')}


def attachment(message):
    for kind in ('animation','document','photo','video','audio','voice'):
        obj=message.get(kind)
        if not obj:
            continue
        if kind=='photo':
            obj=obj[-1]
        name=clean(obj.get('file_name') or MEDIA[kind][1])[:160]
        return dict(kind=kind,file=obj['file_id'],name=name,
                    caption=message.get('caption','')[:1024],message=message.get('message_id'))


def note_menu(cfg,rows,action,text,ts,message=None):
    notes=read_data('notes',{})
    ids=read_data('ids',{})
    files=read_data('attachments',{})
    for k in rows:
        if k not in ids:
            ids[k]=secrets.token_hex(8)
    store_data('ids',ids)
    pending=read_data('pending',{})
    back=[('‹ Все заметки','notes')]

    def card(k,page=0,status=''):
        ident=ids[k]
        entries=list(reversed(list(files.get(k,{}).items())))
        page=min(page,max(0,(len(entries)-1)//6))
        course=rows[k].split(' — ')[0] if k in rows else files[k][entries[0][0]]['course']
        lines=[status,'📚 '+course,notes.get(k,'Без текста'),f'📎 Вложения: {len(entries)}']
        buttons=[]
        for fid,info in entries[page*6:page*6+6]:
            desc=info['name']
            if info['caption']:
                desc+=' · '+clean(info['caption'])
            buttons.append([('📎 '+desc[:44],'open:'+fid),('Убрать','remove:'+fid)])
        nav=[]
        if page:
            nav.append(('← Назад',f'page:{ident}:{page-1}'))
        if (page+1)*6<len(entries):
            nav.append(('Ещё →',f'page:{ident}:{page+1}'))
        if nav:
            buttons.append(nav)
        if k in rows:
            store_data('pending',{'key':k,'expires':ts+600})
            lines.append('Пришли файлы или фото в этот чат. Подпись сохранится с файлом. Отдельное текстовое сообщение заменит текст заметки. Время на отправку — 10 минут.')
            if k in notes:
                buttons.append([('Очистить только текст','clear:'+ident)])
        else:
            lines.append('Долг закрыт. Вложения доступны для просмотра.')
        return reply(cfg,'\n\n'.join(x for x in lines if x),keyboard(*buttons,back))

    if action in ('input','attach'):
        k=pending.get('key')
        if k not in rows or pending.get('expires',0)<ts:
            store_data('pending',{})
            return reply(cfg,'Сначала открой «Заметки», выбери предмет и отправь сообщение ещё раз.',keyboard([('📝 Заметки','notes')]))
        if action=='attach':
            info=attachment(message)
            if not info:
                return reply(cfg,'Отправь вложение как документ.',keyboard(back))
            items=files.setdefault(k,{})
            if info['message'] is not None and any(x['message']==info['message'] for x in items.values()):
                return
            course=rows[k].split(' — ')[0]
            info['course']=course
            items[secrets.token_hex(8)]=info
            store_data('attachments',files)
            store_data('pending',{'key':k,'expires':ts+600})
            if message.get('media_group_id'):
                time.sleep(1)
            return reply(cfg,f"✅ {course}\n📎 {info['name']}\nМожно отправить ещё файлы.",keyboard([('Открыть вложения','edit:'+ids[k]),('Готово','notes')]))
        if len(text)>500 or len(text.splitlines())>12:
            return reply(cfg,'Сократи заметку до 500 символов и 12 строк.',keyboard([('Отмена','cancel')]))
        notes[k]=text
        store_data('notes',notes)
        return card(k,status='✅ Текст сохранён')
    store_data('pending',{})
    if ':' in action:
        mode,ident,*rest=action.split(':')
        if mode in ('open','remove','drop'):
            k=next((k for k,items in files.items() if ident in items),None)
            if k is None:
                return reply(cfg,'Вложение уже убрано.',keyboard(back))
            info=files[k][ident]
            if mode=='open':
                method=MEDIA[info['kind']][0]
                try:
                    telegram(cfg['token'],method,chat_id=cfg['chat'],caption=info['caption'],
                             reply_markup=keyboard([('‹ К заметке','edit:'+ids[k])]),
                             **{info['kind']:info['file']})
                except (Problem,requests.RequestException):
                    return reply(cfg,'Telegram не вернул файл. Попробуй ещё раз или прикрепи его заново.',keyboard(back))
                if k in rows:
                    store_data('pending',{'key':k,'expires':ts+600})
                return
            if mode=='remove':
                return reply(cfg,'Убрать из заметки «'+info['course']+'» файл «'+info['name']+'»? Сообщения в чате сохранятся.',
                             keyboard([('Да, убрать','drop:'+ident),('Отмена','edit:'+ids[k])]))
            del files[k][ident]
            store_data('attachments',files)
            if k not in rows and not files[k]:
                return reply(cfg,'Вложение убрано.',keyboard(back))
            return card(k,status='Вложение убрано.')
        k=next((k for k,v in ids.items() if v==ident),None)
        if k not in rows and not files.get(k):
            return reply(cfg,'Этот долг уже не в списке.',keyboard(back))
        if mode=='clear' and k in rows:
            notes.pop(k,None)
            store_data('notes',notes)
        return card(k,int(rest[0]) if rest else 0)
    lines=['📝 Выбери предмет, чтобы добавить текст, файл или фото.']
    buttons=[]
    for i,(k,v) in enumerate(rows.items(),1):
        course=v.split(' — ')[0]
        count=len(files.get(k,{}))
        lines.append(f'\n{i}. {course} · 📎 {count}\n'+notes.get(k,'Без текста'))
        buttons.append([(f'{i}. '+course[:40]+(f' · 📎 {count}' if count else ''),'edit:'+ids[k])])
    for k,items in files.items():
        if items and k not in rows:
            buttons.append([('🗂 '+next(iter(items.values()))['course'][:42],'edit:'+ids[k])])
    if not buttons:
        lines=['Сейчас долгов нет.']
    reply(cfg,'\n'.join(lines),keyboard(*buttons,BACK))


def handle(cfg,action,event,due,ts):
    rows=read_data('debts',{})
    cal=read_data('calendar',{})
    if action not in ('input','attach','notes') and read_data('pending',{}):
        store_data('pending',{})
    if action in ('menu','cancel'):
        reply(cfg,'🦉 Мои долги · УлГТУ\n'+next_text(due),BOTTOM)
    elif action=='next':
        reply(cfg,next_text(due),KEYBOARD)
    elif action=='debts':
        lines=[f'📚 Долгов: {len(rows)} · последняя проверка']
        if cal.get('asof'):
            lines.append(f"{local(cal['asof']):%d.%m %H:%M} · Ульяновск")
        notes=read_data('notes',{})
        for k,record in rows.items():
            lines.append('\n'+record+('\n📝 '+notes[k] if k in notes else ''))
        reply(cfg,'\n'.join(lines),keyboard([('👨‍🏫 Преподаватели','teachers'),('📝 Заметки','notes')],[('🔄 Проверить сейчас','check')],BACK))
    elif action in ('week','weeks') or action.startswith('week:'):
        show_week(cfg,cal,action,ts)
    elif action=='schedule':
        reply(cfg,full_schedule(cal,ts),keyboard([('Сегодня','today'),('Завтра','tomorrow')],[('📆 На неделю','week'),('Выбрать неделю','weeks')],[('🔄 Проверить сейчас','check')],BACK))
    elif action in ('plan','today','tomorrow','teachers'):
        reply(cfg,calendar_view(cal,action,ts),keyboard([('Сегодня','today'),('Завтра','tomorrow')],[('🔄 Проверить сейчас','check')],BACK))
    elif action=='stats':
        reply(cfg,statistics(rows,ts))
    elif action=='settings' or action.startswith('toggle:'):
        settings(cfg,action)
    elif action in ('notes','input','attach') or action.startswith(('edit:','clear:','page:','open:','remove:','drop:')):
        note_menu(cfg,rows,action,event.get('message',{}).get('text','').strip(),ts,event.get('message',{}))


def run_check(due):
    started = time.time()
    try:
        check(started)
        return started+INTERVAL
    except Exception as exc:
        print('Сбой проверки',type(exc).__name__,flush=True)
        if due <= time.time():
            due = time.time()+INTERVAL
            save(SCHEDULE,due)
        return due


def quiet_at(ts,prefs):
    return prefs['quiet'] and (local(ts).hour>=23 or local(ts).hour<8)


def effective_due(due,prefs):
    if not quiet_at(due,prefs):
        return due
    stamp=local(due)
    return (stamp.replace(hour=8,minute=0,second=0,microsecond=0)+timedelta(days=int(stamp.hour>=23))).timestamp()


def reminders(cal,ts):
    if not cal.get('asof') or ts-cal['asof']>6*3600:
        return {}
    result={}
    for name,events in cal.get('staff',{}).items():
        for start,room,_,_ in events or []:
            if 0<start-ts<=1800:
                result.setdefault((start,name),set()).add(room)
    return result


def tick(cfg,ts):
    prefs=options()
    last=read_data('heartbeat',0)
    if last and ts-last>300:
        store_data('recover',True)
    if ts-last>=60:
        store_data('heartbeat',ts)
    if quiet_at(ts,prefs):
        return
    if read_data('recover',False):
        if prefs['recovery']:
            reply(cfg,'🟢 Бот снова на связи после перерыва более пяти минут.',KEYBOARD)
        store_data('recover',False)
    cal=read_data('calendar',{})
    stamp=local(ts)
    date=str(stamp.date())
    sent=read_data('notifications',{})
    if sent.get('date')!=date:
        sent={'date':date}
    if prefs['plan'] and 20<=stamp.hour<23 and 'plan' not in sent:
        reply(cfg,calendar_view(cal,'plan',ts),BOTTOM)
        sent['plan']=True
        store_data('notifications',sent)
    if prefs['alerts']:
        lines=[]
        for (start,name),rooms in reminders(cal,ts).items():
            key=str(start)+'/'+name
            if key not in sent:
                courses='\n'.join(cal.get('courses',{}).get(name,[]))
                lines.append(f"{name}\n{courses}\n{period(start)} · ауд. {', '.join(sorted(rooms))}")
                sent[key]=True
        if lines:
            reply(cfg,'🔔 Скоро пара у преподавателя\n\n'+'\n\n'.join(lines),keyboard([('Расписание группы','today')],BACK))
            store_data('notifications',sent)


def listen():
    cfg=json.loads(CONFIG.read_text())
    set_group(cfg)
    token,owner=cfg['token'],cfg['chat']
    due=read_data('next',CONFIG.stat().st_mtime+INTERVAL)
    offset=read_data('offset',0)
    while True:
        pending=False
        try:
            now=time.time()
            wake=effective_due(due,options())
            timeout=18 if quiet_at(now,options()) else max(0,min(18,int(wake-now)))
            events=telegram(token,'getUpdates',offset=offset,timeout=timeout,
                            allowed_updates=['message','callback_query'])
            for event in events:
                action=command(event,owner)
                offset=event['update_id']+1
                save(OFFSET,offset)
                if not action or event.get('message',{}).get('date',time.time())<CONFIG.stat().st_mtime:
                    continue
                try:
                    if 'callback_query' in event:
                        telegram(token,'answerCallbackQuery',callback_query_id=event['callback_query']['id'],
                                 text='Проверяю ЛК…' if action=='check' else '')
                    elif action=='check':
                        telegram(token,'sendChatAction',chat_id=owner,action='typing')
                except Exception:
                    pass
                if action=='check':
                    pending=True
                    store_data('pending',{})
                else:
                    handle(cfg,action,event,due,time.time())
            if pending or (time.time()>=wake and not quiet_at(time.time(),options())):
                due=run_check(due)
            pending=False
            tick(cfg,time.time())
        except Exception as exc:
            print('Обработка событий',type(exc).__name__,flush=True)
            if pending or (time.time()>=effective_due(due,options()) and not quiet_at(time.time(),options())):
                due=run_check(due)
            time.sleep(5)


if __name__ == '__main__':
    os.umask(0o077)
    HOME.mkdir(mode=0o700,parents=True,exist_ok=True)
    try:
        if sys.argv[1:]==['setup']:
            setup()
        elif sys.argv[1:]==['check']:
            set_group(read_data('config',{}))
            check()
        elif sys.argv[1:]==['listen']:
            listen()
        else:
            sys.exit('python bot.py setup | check | listen')
    except Problem as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit('Сбой проверки: '+type(exc).__name__)
