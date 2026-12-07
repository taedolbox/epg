import threading
import time

from flask import jsonify, send_file

from .setup import *
from .sync_myepg import SyncMyEPG, TARGETS


class ModuleXml(PluginModuleBase):
    def __init__(self, P):
        super(ModuleXml, self).__init__(P, name='xml', first_menu='setting', scheduler_desc='EPG 생성 (MyEPG -> HDHomeRun/Alive)')
        self.db_default = {
            f'{self.name}_db_version': '2',
            f'{self.name}_auto_start': 'True',
            f'{self.name}_interval': '0 */2 * * *',
            # 비워두면 /data/plugins/myepg/file/xmltv.xml 등을 자동 탐색
            'xml_source_path': '',
            'xml_source_url': '',
            'xml_output_dir': '/data/xmltv',
            'xml_template_dir': '/data/xmltv',
            'xml_state_path': '/data/xmltv/.myepg_sync_state.json',
            'xml_lock_path': '/data/xmltv/.epg_sync.lock',
            'xml_alias_path': '',
            'xml_min_match_ratio': '0.5',
            f'{self.name}_updated_hdhomerun': '',
            f'{self.name}_updated_alive': '',
            f'{self.name}_updated_alive_all': '',
        }

    def process_menu(self, page, req):
        try:
            arg = P.ModelSetting.to_dict()
            arg['sub'] = self.name
            arg['is_include'] = F.scheduler.is_include(self.get_scheduler_name())
            arg['is_running'] = F.scheduler.is_running(self.get_scheduler_name())
            arg['status'] = SyncMyEPG.get_status()
            if page == 'setting':
                for tmp in ('hdhomerun', 'alive', 'alive_all'):
                    arg[tmp] = ToolUtil.make_apikey_url(f'/{P.package_name}/api/xml/{tmp}')
            return render_template(f'{P.package_name}_{self.name}_{page}.html', arg=arg)
        except Exception as e:
            logger.error(f'Exception:{str(e)}')
            logger.error(traceback.format_exc())
            return render_template('sample.html', title=f'PluginModuleBase-process_menu {P.package_name}/{self.name}/{page}')

    def process_command(self, command, arg1, arg2, arg3, req):
        try:
            ret = {'ret': 'success'}
            if command == 'make':
                target = arg1 if arg1 in TARGETS else None
                self.start_async(force=False, only=target)
                ret = {'ret': 'success', 'msg': '생성을 시작합니다.'}
            elif command == 'force':
                target = arg1 if arg1 in TARGETS else None
                self.start_async(force=True, only=target)
                ret = {'ret': 'success', 'msg': '강제 재생성을 시작합니다.'}
            elif command == 'status':
                ret = {'ret': 'success', 'data': SyncMyEPG.get_status()}
            return jsonify(ret)
        except Exception as e:
            logger.error(f'Exception:{str(e)}')
            logger.error(traceback.format_exc())
            return jsonify({'ret': 'danger', 'msg': str(e)})

    def process_api(self, sub, req):
        try:
            if sub == 'status':
                return jsonify(SyncMyEPG.get_status())
            output_filepath = SyncMyEPG.output_path(sub)
            if output_filepath is None:
                return jsonify({'ret': 'danger', 'msg': f'unknown target: {sub}'})
            if not os.path.exists(output_filepath):
                result = SyncMyEPG.run(force=True, only=sub if sub in TARGETS else None)
                if result.get('ret') == 'fail':
                    return jsonify(result)
            if not os.path.exists(output_filepath):
                return jsonify({'ret': 'danger', 'msg': 'file not found'})
            return send_file(output_filepath, mimetype='application/xml')
        except Exception as e:
            logger.error(f'Exception:{str(e)}')
            logger.error(traceback.format_exc())
            return jsonify({'ret': 'danger', 'msg': str(e)})

    def scheduler_function(self):
        result = SyncMyEPG.run()
        logger.info('[EPG] scheduler result: %s', result.get('ret'))

    def start_async(self, force=False, only=None):
        def _worker():
            time.sleep(0.5)
            SyncMyEPG.run(force=force, only=only)

        thread = threading.Thread(target=_worker)
        thread.daemon = True
        thread.start()
        return thread
