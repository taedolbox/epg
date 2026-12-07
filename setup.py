from plugin import *

setting = {
    'filepath': __file__,
    'use_db': True,
    'use_default_setting': True,
    'home_module': None,
    'menu': {
        'uri': __package__,
        'name': 'EPG (taedolbox)',
        'list': [
            {
                'uri': 'xml',
                'name': 'EPG 생성',
                'list': [
                    {'uri': 'setting', 'name': '설정'},
                ]
            },
            {
                'uri': 'log',
                'name': '로그',
            },
        ]
    },
    'setting_menu': None,
    'default_route': 'normal',
}

EPG_DATA_DB_BIND_KEY = 'epg_data'

P = create_plugin_instance(setting)

try:
    EPG_DATA_DB_PATH = os.path.join(os.path.dirname(__file__), 'files', f'{EPG_DATA_DB_BIND_KEY}.db')
    os.makedirs(os.path.dirname(EPG_DATA_DB_PATH), exist_ok=True)
    F.app.config['SQLALCHEMY_BINDS'][EPG_DATA_DB_BIND_KEY] = f"sqlite:///{EPG_DATA_DB_PATH}?check_same_thread=False"
    P.ModelSettingDATA = get_model_setting(EPG_DATA_DB_BIND_KEY, P.logger)

    from sqlalchemy import MetaData, create_engine
    from sqlalchemy.orm import scoped_session, sessionmaker

    from .model_channel import ModelEpgChannel
    from .model_content import ModelEpgContent
    from .model_program import ModelEpgProgram

    from .mod_xml import ModuleXml

    P.db = create_engine(F.app.config['SQLALCHEMY_BINDS'][EPG_DATA_DB_BIND_KEY])
    metadata = MetaData()
    P.db_session = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=P.db))
    with F.app.app_context():
        F.db.engines[EPG_DATA_DB_BIND_KEY] = P.db

    P.set_module_list([ModuleXml])

    # 기존 epg 설정(xml_auto_start=False 등)을 그대로 물려받으면 자동 갱신이 꺼진 채로 동작한다.
    # 한 번만 자동 갱신 기본값으로 승격한다.
    try:
        if P.ModelSetting.get('xml_db_version') != '2':
            P.ModelSetting.set('xml_db_version', '2')
            P.ModelSetting.set('xml_interval', '0 */2 * * *')
            P.ModelSetting.set('xml_auto_start', 'True')
            P.logger.info('[EPG] settings migrated to auto-sync defaults')
    except Exception as e:
        P.logger.error(f'[EPG] settings migration failed: {e}')

except Exception as e:
    P.logger.error(f'Exception:{str(e)}')
    P.logger.error(traceback.format_exc())

logger = P.logger
