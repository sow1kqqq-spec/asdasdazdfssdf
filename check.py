import os, tempfile, json
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
from PIL import Image
with tempfile.TemporaryDirectory() as path:
    os.environ.update(BOT_TOKEN="123456:offline", DATA_DIR=path)
    os.environ.pop("YOUTUBE_COOKIES_B64", None)
    import bot as b
    api=b.bot=Mock()
    api.get_user_profile_photos.return_value=None
    owner=Obj(id=b.ADMIN_USER_ID)
    chat=Obj(id=owner.id,type="private")
    msg=Obj(chat=chat,from_user=owner,text="/start",message_id=9)
    b.send_welcome(msg)
    api.send_photo.assert_not_called()
    assert api.send_message.call_args.args[1]==b.WELCOME_TEXT_HTML
    msg.text="/help"
    b.send_welcome(msg)
    assert api.send_photo.call_args.args[1].name.endswith("guide.png")
    b.handle_sub_check_callback(Obj(id="a",message=msg,from_user=owner))
    assert api.send_photo.call_count==1
    group=Obj(id=-5,type="supergroup")
    b.remember_group(Obj(chat=group))
    assert b.group_counts()==(0,0,1)
    api.get_chat_member.return_value=Obj(status="administrator")
    b.check_one_group()
    assert b.group_counts()==(1,1,0)
    for i,role in enumerate(("member","administrator","left","kicked")):
        b.track_group(Obj(chat=group,new_chat_member=Obj(status=role),date=100+i))
        assert b.group_counts()==(int(i==1),int(i<2),0)
    b.admin_panel_command(msg)
    assert "правами" in api.send_message.call_args.args[1]
    b.search_session_cache["s"]=dict(tracks=[dict(duration=194,display="Тест",id=str(i)) for i in range(10)])
    assert json.loads(b.build_search_keyboard("s").to_json())["inline_keyboard"][-1][0]["style"]=="success"
    buf=b.create_quote_sticker_webp(1,"🌹 𝑺𝒄𝒂𝒓𝒍𝒆𝒕 𝒓𝒐𝒔𝒆 🩸","Привет, как дела?","Админ")
    im=Image.open(buf)
    assert max(im.size)==512 and im.format=="WEBP"
    if os.getenv("PREVIEW"): im.save(os.environ["PREVIEW"])
    msg.text="/q"
    msg.quote=Obj(text="фрагмент")
    msg.reply_to_message=Obj(text="весь фрагмент текста",from_user=Obj(id=1,first_name="Имя"),message_id=3)
    with patch.object(b.threading,"Thread",side_effect=lambda target,daemon:Obj(start=target)), patch.object(b,"create_quote_sticker_webp") as render:
        b.handle_quote_command(msg)
        assert render.call_args.args[2]=="фрагмент"
    print("OK")

    import wave
    src=os.path.join(b.DOWNLOAD_DIR,"short.wav")
    with wave.open(src,"wb") as w:
        w.setparams((1,2,16000,0,"NONE",""))
        w.writeframes(bytes(8000))
    ydl=Mock()
    ydl.prepare_filename.return_value=os.path.join(b.DOWNLOAD_DIR,"unknown.ogg")
    item=b._finalize_downloaded_audio(ydl,dict(title="Test",requested_downloads=[dict(filepath=src)]))
    assert item["path"]==src
    delivered=Obj(chat=Obj(id=1,type="private"),audio=Obj(file_unique_id="autouid",file_id="auto1",
                  title="Test",performer="Tester"))
    api.send_audio.return_value=delivered
    b.send_downloaded_song(1,2,item)
    api.send_audio.assert_called_once()
    assert os.path.exists(src) and not os.path.exists(src[:-4]+"_clean.mp3")
    assert "ограничил" in b.audio_reason(Exception("403"))
    assert "много" in b.audio_reason(Exception("429"))
    print("Audio OK")
    b.handle_all_text(Obj(via_bot=Obj(id=b.BOT_ID)))
    with patch("builtins.open",side_effect=FileNotFoundError):
        b.send_screen(1,True)
        assert api.send_message.call_args.args[1]==b.GUIDE_TEXT
    api.send_message.reset_mock()
    b.admin_panel_command(Obj(chat=group,from_user=owner))
    api.send_message.assert_not_called()
    b.remember_group(Obj(chat=Obj(id=-9,type="group")))
    api.get_chat_member.side_effect=TimeoutError()
    b.check_one_group()
    assert b.group_counts()==(0,0,1)
    with Image.open(os.path.join(b.ASSETS,"banner.png")) as banner:
        assert banner.size==(640,360)
    print("UI OK")
    from unittest.mock import AsyncMock
    assert "DRM" in b.audio_reason(Exception("This video is DRM protected"))
    fake = Obj(recognize=AsyncMock(side_effect=Exception("RateLimited")))
    with patch.object(b,"Shazam",return_value=fake):
        for _ in range(2):
            try:
                b.run_shazam_batch([b"one",b"two"])
                raise AssertionError("rate limit ignored")
            except b.RecognitionUnavailable as exc:
                assert "минуту" in str(exc)
        assert fake.recognize.await_count==1
        b._shazam_next=0
        fake.recognize=AsyncMock(return_value={"track":{"title":"Test"}})
        with patch.object(b,"AUDD_API_TOKEN",""):
            assert b.extract_and_recognize(src)["title"]=="Test"
        assert isinstance(fake.recognize.await_args.args[0],bytes)
        assert not any(n.startswith("recognize_") for n in os.listdir(b.DOWNLOAD_DIR))
    print("Recognition OK")
    api.user.username="ExampleBot"
    audio=Obj(file_id="file")
    for kind in ("group","supergroup"):
        request=Obj(chat=Obj(id=-99,type=kind),from_user=Obj(id=77),message_id=222,reply_to_message=None)
        with patch.object(b,"check_user_subscription",side_effect=AssertionError("group subscription")), patch.object(b,"show_track_selection") as search, patch.object(b,"process_link_download") as download, patch.object(b,"handle_telegram_media_shazam") as recognize, patch.object(b,"ask_group_shazam_confirmation") as prompt:
            api.send_photo.reset_mock()
            api.send_message.reset_mock()
            request.text="/start@ExampleBot"
            b.send_welcome(request)
            api.send_message.assert_called_once_with(-99,b.WELCOME_TEXT_HTML,parse_mode="HTML")
            request.text="/help"
            b.send_welcome(request)
            assert api.send_message.call_args.args[1]==b.GROUP_HELP
            api.send_photo.assert_not_called()
            for request.text in ("обычная беседа","/find@OtherBot тест"):
                b.handle_all_text(request)
            search.assert_not_called()
            for request.text in ("найди тест","/find@ExampleBot тест","@ExampleBot тест"):
                b.handle_all_text(request)
                search.assert_called_once_with(request,"тест",owner_id=77)
                search.reset_mock()
            request.text="/download@ExampleBot https://www.tiktok.com/video/123"
            b.handle_all_text(request)
            download.assert_called_once_with(request,"https://www.tiktok.com/video/123",auto_shazam=False)
            request.text="/shazam@ExampleBot"
            request.reply_to_message=Obj(video=None,video_note=None,voice=None,audio=audio,document=None)
            b.handle_all_text(request)
            recognize.assert_called_once_with(request,request.reply_to_message)
            media=Obj(chat=request.chat,from_user=request.from_user,video=None,video_note=None,voice=None,audio=audio,document=None,caption="")
            b.handle_direct_media(media)
            prompt.assert_called_once_with(media)
            media.caption="/shazam@ExampleBot"
            b.handle_direct_media(media)
            recognize.assert_called_with(media,media)
            request.text="тест"
            request.reply_to_message=Obj(from_user=Obj(id=b.BOT_ID))
            b.handle_all_text(request)
            search.assert_called_once_with(request,"тест",owner_id=77)
    print("Group and supergroup OK")
    api.user.can_join_groups=True
    api.user.can_read_all_group_messages=False
    api.get_my_description.return_value=Obj(description="Своё описание")
    b.setup_intro()
    api.set_my_description.assert_not_called()
    api.get_my_description.return_value=Obj(description="")
    b.setup_intro()
    api.set_my_description.assert_called_once_with(description=b.INTRO_TEXT)
    print("Intro OK")
    polling=b.PollingBot("123456:offline",threaded=False)
    reset=b.requests.ConnectionError("Connection aborted.",ConnectionResetError(104,"Connection reset by peer"))
    limited=b.apihelper.ApiTelegramException("getUpdates",None,dict(error_code=429,description="slow",parameters=dict(retry_after=9)))
    gateway=b.apihelper.ApiHTTPException("getUpdates",Obj(status_code=502,reason="Bad Gateway",text=""))
    with patch.object(b.apihelper,"_get_req_session") as session, patch.object(polling.shutdown_event,"wait",return_value=False) as pause:
        with patch.object(b.apihelper,"get_updates",side_effect=[reset,b.requests.Timeout(),gateway,limited,[]]) as fetch:
            assert polling.get_updates(offset=71,timeout=30,long_polling_timeout=20)==[]
            assert fetch.call_count==5 and all(c.kwargs["offset"]==71 for c in fetch.call_args_list)
            assert [c.args[0] for c in pause.call_args_list]==[1,2,4,9]
            assert session.return_value.close.call_count==2
        with patch.object(b.apihelper,"set_webhook",side_effect=[reset,True]) as startup:
            assert polling.telegram_request(polling.remove_webhook) is True
            assert startup.call_count==2
        denied=b.apihelper.ApiTelegramException("getUpdates",None,dict(error_code=401,description="Unauthorized"))
        with patch.object(b.apihelper,"get_updates",side_effect=denied) as fetch:
            try:
                polling.get_updates()
                raise AssertionError("401 swallowed")
            except b.apihelper.ApiTelegramException:
                assert fetch.call_count==1
        pause.return_value=True
        with patch.object(b.apihelper,"get_updates",side_effect=reset) as fetch:
            assert polling.get_updates()==[] and fetch.call_count==1
    print("Telegram reset, timeout, 502, 429, offset, startup, 401 and shutdown OK")

    assert b.soundcloud_link("https://m.soundcloud.com/a/b).")=="https://soundcloud.com/a/b"
    assert not b.soundcloud_link("https://soundcloud.com.example.org/test")
    assert not b.soundcloud_link("https://x.example/?url=soundcloud.com")
    assert not b.soundcloud_link("https://fake@soundcloud.com/user/song")
    with patch.object(b.threading,"Thread",side_effect=lambda target,daemon:Obj(start=target)), patch.object(b,"download_song_ytdlp") as fetch, patch.object(b,"safe_edit") as edit, patch.object(b,"safe_reply",return_value=Obj(message_id=7)) as reply:
        fetch.side_effect=b.AudioError(b.audio_reason(Exception("This video is DRM protected")))
        for url in ("https://soundcloud.com/example/title","https://on.soundcloud.com/ShortCode","https://snd.sc/test"):
            b.process_link_download(msg,url)
            fetch.assert_called_with(url)
            assert "DRM" in edit.call_args.args[0]
            assert "reply_markup" not in edit.call_args.kwargs
        fetch.reset_mock()
        b.process_link_download(msg,"https://soundcloud.com/example/sets/album")
        fetch.assert_not_called()
        assert "отдельный" in reply.call_args.args[1]
        fetch.side_effect=None
        testfile=os.path.join(path,"empty-test.mp3")
        open(testfile,"wb").close()
        fetch.return_value={"path":testfile}
        with patch.object(b,"send_downloaded_song") as send:
            b.process_link_download(msg,"https://soundcloud.com/example/title")
            send.assert_called_once()
            assert not os.path.exists(testfile)
    print("SoundCloud link routing, errors and simulated delivery OK")

    import subprocess
    library=os.path.join(path,"music")
    os.makedirs(library,exist_ok=True)
    file=os.path.join(library,"sample.mp3")
    subprocess.run([b.FFMPEG_PATH,"-loglevel","error","-f","lavfi","-i","anullsrc","-t","1",
                    "-metadata","artist=Example","-metadata","title=Night",file],check=True)
    api.send_audio.reset_mock()
    with patch.dict(os.environ,MUSIC_LIBRARY_DIR=library),patch.object(b,"download_song_ytdlp",side_effect=b.AudioError("DRM")),patch.object(b.requests,"get") as meta:
        meta.return_value.json.return_value={"title":"Night by Example","author_name":"Example"}
        b.deliver_soundcloud_audio(owner.id,1,"https://on.soundcloud.com/Test")
        api.send_audio.assert_called_once()
        assert api.send_audio.call_args.kwargs["title"]=="Night"
        assert not b.send_library_audio(-1,1,"url")
        assert not b.send_library_audio(123,1,"url")
        assert not b.find_library_audio(library,"Example","Night Remix")
        assert not b.find_library_audio(library,"Other","Night")
        b.deliver_soundcloud_audio(owner.id,1,"url",dict(artist="Example",title="Night"))
        assert api.send_audio.call_count==2 and meta.call_count==1 and os.path.exists(file)
        b.shutil.copyfile(file,os.path.join(library,"duplicate.mp3"))
        assert not b.find_library_audio(library,"Example","Night")
    print("Local library fallback, file preservation, exact matches and isolation OK")
