import asyncio, hashlib, uuid, inspect

async def publish_file(path, user, filename, content_type):
    if not isinstance(user, dict) or not user.get('id'):
        raise ValueError('Не удалось определить владельца файла.')
    from open_webui.models.files import FileForm, Files
    from open_webui.storage.provider import Storage
    file_id = str(uuid.uuid4())
    stored_name = file_id + '_' + filename
    def upload():
        with path.open('rb') as f:
            return Storage.upload_file(f, stored_name, {'OpenWebUI-User-Id': user['id'], 'OpenWebUI-File-Id': file_id})
    content, stored_path = await asyncio.to_thread(upload)
    digest = hashlib.sha256(content).hexdigest()
    form = FileForm(id=file_id, hash=digest, filename=filename, path=stored_path,
                    data={}, meta={'name':filename,'content_type':content_type,'size':len(content),'file_hash':digest})
    record = Files.insert_new_file(user['id'], form)
    if inspect.isawaitable(record): record = await record
    if not record:
        await asyncio.to_thread(Storage.delete_file, stored_path)
        raise RuntimeError('Панель не смогла зарегистрировать файл.')
    return '/api/v1/files/' + file_id + '/content'
