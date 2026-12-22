import tempfile
import os
import getpass

with tempfile.TemporaryDirectory() as folder:
    os.environ['BOT_DATA'] = folder
    import bot
    try:
        cfg = dict(login=input('Логин УлГТУ: ').strip(), password=getpass.getpass('Пароль УлГТУ: '))
        cfg['group']=input('Группа как в расписании УлГТУ: ').strip()
        bot.set_group(cfg)
        rows = bot.fetch(cfg,None)
        print(*bot.summary(None,rows),sep='\n')
        print('Сравните со вкладкой «Задолженность». В Telegram ничего не отправлено.')
    except bot.Problem as exc:
        print(exc)
    except Exception as exc:
        print('Ошибка подключения или чтения страницы:',type(exc).__name__)
