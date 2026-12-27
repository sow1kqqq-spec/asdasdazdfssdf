import os, tempfile, json
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
from PIL import Image
with tempfile.TemporaryDirectory() as path:
    os.environ.update(BOT_TOKEN="123456:offline", DATA_DIR=path)
    os.environ.pop("YOUTUBE_COOKIES_B64", None)
    import bot as b
    real_search=b.search_soundcloud_tracks
    b.search_soundcloud_tracks=Mock(return_value=[])
    archive_search=b.search_archive
    b.search_archive=Mock(return_value=())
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
    audio=Obj(file_unique_id="uid",file_id="file",title="Тёплый вечер",performer="Тест")
    msg.reply_to_message=Obj(audio=audio)
    msg.text="/addtrack"
    b.manage_track(msg)
    b.inline_music(Obj(id="q",query="вечер теплый",from_user=owner,offset=""))
    result=json.loads(api.answer_inline_query.call_args.args[1][0].to_json())
    assert result["audio_file_id"]=="file" and result["type"]=="audio"
    msg.text="/deltrack"
    b.manage_track(msg)
    assert not b.inline_tracks("вечер",0)[0]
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
    assert b.inline_tracks("test",0,1)[0] and not b.inline_tracks("test",0,2)[0]
    delivered.audio.file_id="auto2"
    b.index_sent_audio(delivered)
    auto_rows=b.inline_tracks("test",0,1)[0]
    assert len(auto_rows)==1 and json.loads(auto_rows[0].to_json())["audio_file_id"]=="auto2"
    b.manage_track(Obj(chat=delivered.chat,from_user=Obj(id=1),text="/unsave",reply_to_message=delivered))
    assert not b.inline_tracks("test",0,1)[0]
    b.index_sent_audio(Obj(chat=group,audio=delivered.audio))
    b.index_sent_audio(Obj(chat=delivered.chat,audio=delivered.audio,has_protected_content=True))
    assert not b.inline_tracks("test",0,group.id)[0] and not b.inline_tracks("test",0,1)[0]
    print("Private auto-index, isolation, refresh and removal OK")
    api.send_audio.assert_called_once()
    assert os.path.exists(src) and not os.path.exists(src[:-4]+"_clean.mp3")
    assert "ограничил" in b.audio_reason(Exception("403"))
    assert "много" in b.audio_reason(Exception("429"))
    msg.caption="/addtrack"
    msg.audio=audio
    audio.file_id="sample"
    msg.video=msg.video_note=msg.voice=msg.document=None
    b.handle_direct_media(msg)
    assert b.inline_tracks("вечер",0)[0]
    print("Audio OK")
    b.inline_music(Obj(id="empty",query="",from_user=owner,offset=""))
    assert json.loads(api.answer_inline_query.call_args.args[1][0].to_json())["type"]=="audio"
    with patch.object(b,"check_user_subscription",return_value=False):
        b.inline_music(Obj(id="blocked",query="вечер",from_user=Obj(id=55),offset=""))
        assert not api.answer_inline_query.call_args.args[1]
        assert api.answer_inline_query.call_args.kwargs["button"].start_parameter=="subscribe"
    private_audio=Obj(file_unique_id="unique2",file_id="telegram_file_2",title="ЧСВ",performer="Lida")
    saved=Obj(chat=Obj(id=123,type="private"),from_user=Obj(id=123),message_id=11,
              audio=private_audio,caption="/save",video=None,video_note=None,voice=None,document=None)
    b.handle_direct_media(saved)
    with patch.object(b,"check_user_subscription",return_value=True), patch.object(b.requests,"get",side_effect=AssertionError("external lookup")):
        b.inline_music(Obj(id="match",query="lida - чсв",from_user=saved.from_user,offset=""))
        entry=json.loads(api.answer_inline_query.call_args.args[1][0].to_json())
        assert entry["type"]=="audio" and entry["audio_file_id"]=="telegram_file_2"
        assert not entry.get("input_message_content") and not entry.get("url")
        assert api.answer_inline_query.call_args.kwargs["is_personal"]
        b.inline_music(Obj(id="none",query="lida - чсв",from_user=owner,offset=""))
        assert api.answer_inline_query.call_args.args[1]==[]
        assert api.answer_inline_query.call_args.kwargs["button"].start_parameter=="audio"
        saved.caption="/unsave"
        b.handle_direct_media(saved)
        assert not b.inline_tracks("чсв",0,123)[0]
    print("Audio-only inline OK")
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
    with b.closing(b.sqlite3.connect(b.GROUP_DB)) as db, db:
        db.executemany("INSERT INTO tracks VALUES(?,?,?,?)",[(f"page{i}",f"test{i}","Page","page") for i in range(22)])
        db.execute("INSERT INTO personal_tracks VALUES(?,?,?,?,?)",(123,"page1","personal","Page","page"))
    first_page,next_page=b.inline_tracks("page",0,123)
    last_page,end=b.inline_tracks("page",int(next_page),123)
    ids=[json.loads(entry.to_json())["audio_file_id"] for entry in first_page+last_page]
    assert len(first_page)==20 and len(last_page)==2 and not end
    assert ids[0]=="personal" and len(set(ids))==22 and "test1" not in ids
    print("Pagination and deduplication OK")
    assert len(b.OPEN_TRACKS)>5000
    with patch.object(b,"check_user_subscription",return_value=True):
        b.inline_music(Obj(id="catalog",query="Komiku - Ambiant Shock",from_user=Obj(id=918),offset=""))
        first=json.loads(api.answer_inline_query.call_args.args[1][0].to_json())
        assert first["type"]=="audio" and first["performer"]=="Komiku" and first["title"]=="Ambiant Shock"
        assert first["audio_url"].endswith(".mp3") and not first.get("input_message_content")
        first_page,cursor=b.inline_audio_page("komiku","",918)
        second_page,_=b.inline_audio_page("komiku",cursor,918)
        assert cursor and second_page and not {x.id for x in first_page}.intersection(x.id for x in second_page)
        assert not b.inline_audio_page("lida чсв","",918)[0]
    print("Automatic MP3 search OK",len(b.OPEN_TRACKS))

    b.search_archive=archive_search
    info={"metadata":{"licenseurl":b.cc0_url},"files":[
        dict(name="Blue Piano.mp3",artist="Trio",title="Blue Piano",size="3000000",length="187"),
        dict(name="Blue Piano preview.mp3",size="500000",length="31"),
        dict(name="Blue Piano short.mp3",size="500000",length="12")]}
    def archive_get(url, **kwargs):
        response=Mock()
        response.json.return_value=info if "/metadata/" in url else {"response":{"docs":[{"identifier":"test"}]}}
        return response
    with patch.object(b.requests,"get",side_effect=archive_get):
        page,end=b.inline_audio_page("trio blue piano","",918)
        assert len(page)==1 and not end and page[0].audio_url.endswith("/test/Blue%20Piano.mp3")
        assert len(b.archive_files("test",["piano"]))==1
        info["metadata"]["licenseurl"]=""
        assert not b.archive_files("test",["piano"])
    with patch.object(b.requests,"get",side_effect=b.requests.Timeout):
        assert not b.search_archive("offline test")
    print("Archive audio fallback OK")

    choice=b.open_choices("Komiku Ambiant Shock")[0]
    delivered.audio=Obj(file_unique_id="publicuid",file_id="shared1",title=choice["title"],performer=choice["artist"])
    call=Obj(id="pick",data="pick:"+choice["id"]+":1",from_user=Obj(id=1),
             message=Obj(chat=delivered.chat,message_id=88,reply_to_message=None))
    with patch.object(b,"check_user_subscription",return_value=True), patch.object(b.threading,"Thread",side_effect=lambda target,daemon:Obj(start=target)):
        b.handle_picked_track(call)
    for account in (1,2):
        page,end=b.inline_audio_page("komiku ambiant shock","",account)
        assert len(page)==1 and json.loads(page[0].to_json())["audio_file_id"]=="shared1"
    print("Shared open audio and deduplication OK")

    b.search_soundcloud_tracks=real_search
    b.soundcloud_labels.cache_clear()
    assert b.search_key("звездои"+chr(774))==b.search_key("звездой")
    with patch.object(b,"YoutubeDL") as client, patch.object(b,"search_archive",return_value=()), patch.object(b,"check_user_subscription",return_value=True):
        extract=client.return_value.__enter__.return_value.extract_info
        extract.return_value={"entries":[dict(title="Blue Piano",uploader="Trio",duration=180,url="https://soundcloud.com/test/blue")]}
        with b.closing(b.sqlite3.connect(b.GROUP_DB)) as db,db:
            db.execute("INSERT INTO personal_tracks VALUES(?,?,?,?,?)",(912,"blueid","bluefile","Trio — Blue Piano","trio blue piano"))
        def run_inline(user):
            b.inline_music(Obj(id="meta",query="trio blue pianoo",from_user=Obj(id=user),offset=""))
            return api.answer_inline_query.call_args.args[1]
        before=len(b.text_search_cache)
        hit=run_inline(912)
        assert len(hit)==1 and json.loads(hit[0].to_json())["audio_file_id"]=="bluefile"
        assert not run_inline(913)
        assert "SoundCloud" in api.answer_inline_query.call_args.kwargs["button"].text
        assert len(b.text_search_cache)==before
        assert extract.call_args.args[0]=="scsearch10:trio blue pianoo"
        assert extract.call_args.kwargs==dict(download=False,process=False)
        extract.side_effect=RuntimeError("offline")
        b.soundcloud_labels.cache_clear()
        assert not run_inline(912)
        assert "недоступен" in api.answer_inline_query.call_args.kwargs["button"].text
    print("SoundCloud metadata, private matching, NFC and failure handling OK")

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

    assert not b.matching_open_tracks("lida")
    assert not b.matching_open_tracks("lida фото со звездой")
    assert {row[3] for row in b.matching_open_tracks("holid")} >= {"Holiday Weasel","Holiday Recordings"}
    with b.closing(b.sqlite3.connect(b.GROUP_DB)) as db,db:
        db.executemany("INSERT INTO personal_tracks VALUES(?,?,?,?,?)",[
            (881,"holiday","wrong","Holiday Weasel","holiday weasel"),
            (881,"photo","right","Lida — Фото со звездой","lida фото со звездой")])
    for term in ("lida","lida - фото со звездой","фото со звез","LIDA — фото со звездои"+chr(774)):
        page,_=b.inline_audio_page(b.search_key(term),"",881)
        assert [json.loads(r.to_json())["audio_file_id"] for r in page]==["right"]
    with patch.object(b,"search_soundcloud_tracks",return_value=[dict(artist="Unknown",title="Holiday Weasel")]):
        b.soundcloud_labels.cache_clear()
        assert not b.soundcloud_labels("lida",1)
    api.user.username="tiktokmaxsearchbot"
    b.audio_help(msg)
    keyboard=json.loads(api.send_message.call_args.kwargs["reply_markup"].to_json())
    assert keyboard["inline_keyboard"][0][0]["switch_inline_query"]==""
    print("Lida / Holiday regression and blank search button OK")

    channel=b.types.Chat(-100999,"channel",title="Library")
    origin=b.types.MessageOriginChannel(1,channel,1)
    cfg=Obj(chat=chat,from_user=Obj(id=111),text="/musicchannel",reply_to_message=Obj(forward_origin=origin))
    api.reset_mock(side_effect=True)
    api.get_chat.return_value=channel
    api.get_chat_member.return_value=Obj(status="administrator",can_post_messages=False)
    b.configure_music_channel(cfg)
    assert b.music_channel() is None
    cfg.from_user=owner
    b.configure_music_channel(cfg)
    assert b.music_channel() is None
    api.get_chat_member.return_value.can_post_messages=True
    channel.username="public"
    b.configure_music_channel(cfg)
    assert b.music_channel() is None
    channel.username=None
    b.configure_music_channel(cfg)
    assert b.music_channel()==channel.id
    api.send_audio.reset_mock()
    def recording(uid,file_id):
        return Obj(file_unique_id=uid,file_id=file_id,title=uid,performer="Studio",file_name=uid+".mp3")
    b.index_sent_audio(Obj(chat=chat,audio=recording("personalonly","private")))
    api.send_audio.assert_not_called()
    assert not b.inline_tracks("personalonly",0,919)[0]
    api.send_audio.return_value=Obj(audio=recording("channeldemo","stored"))
    add=Obj(chat=chat,from_user=owner,text="/addtrack",reply_to_message=Obj(audio=recording("channeldemo","original")))
    b.manage_track(add)
    b.manage_track(add)
    api.send_audio.assert_called_once_with(channel.id,"original",disable_notification=True,timeout=30)
    def shared_id(term):
        page,_=b.inline_audio_page(term,"",919)
        return json.loads(page[0].to_json())["audio_file_id"]
    assert shared_id("channeldemo")=="stored"
    api.send_audio.return_value=Obj(audio=recording("ccrecording","ccstored"))
    b.index_sent_audio(Obj(chat=chat,audio=recording("ccrecording","ccorig")),open_url="https://example.invalid/open.mp3")
    assert shared_id("ccrecording")=="ccstored"
    post=Obj(chat=Obj(id=-100444),audio=recording("newpost","newid"))
    b.index_channel_post(post)
    assert not b.inline_tracks("newpost",0,919)[0]
    post.chat=channel
    post.has_protected_content=True
    b.index_channel_post(post)
    assert not b.inline_tracks("newpost",0,919)[0]
    post.has_protected_content=False
    b.index_channel_post(post)
    assert shared_id("newpost")=="newid"
    api.send_audio.side_effect=RuntimeError("channel unavailable")
    add.reply_to_message.audio=recording("failedcopy","bad")
    b.manage_track(add)
    assert not b.inline_tracks("failedcopy",0,919)[0]
    cfg.text="/musicchannel off"
    b.configure_music_channel(cfg)
    assert b.music_channel() is None
    print("Private channel binding, permissions, audio indexing, deduplication, failure and disconnect OK")

    api.get_chat.reset_mock()
    b.setup_music_channel()
    api.get_chat.assert_not_called()
    assert b.music_channel() is None
    with b.closing(b.sqlite3.connect(b.GROUP_DB)) as db,db:
        db.execute("DELETE FROM music_channel")
    channel.id=b.DEFAULT_MUSIC_CHANNEL
    api.get_chat_member.return_value.can_post_messages=False
    b.setup_music_channel()
    assert b.music_channel() is None
    api.get_chat_member.return_value.can_post_messages=True
    b.setup_music_channel()
    api.get_chat.assert_called_with(-1005746132019)
    assert b.music_channel()==-1005746132019
    b.configure_music_channel(cfg)
    b.setup_music_channel()
    assert b.music_channel() is None
    cfg.text="/musicchannel on"
    b.configure_music_channel(cfg)
    assert b.music_channel()==-1005746132019
    print("Default channel, denied access, persistent off and reactivation OK")
    api.get_chat_member.return_value.can_post_messages=False
    b.setup_music_channel()
    assert b.music_channel() is None
    api.get_chat_member.return_value.can_post_messages=True
    b.setup_music_channel()
    assert b.music_channel()==b.DEFAULT_MUSIC_CHANNEL

    post=Obj(chat=channel,audio=recording("everyone","channel-result"),caption="Concert session")
    b.index_channel_post(post)
    post.caption="Live session"
    b.index_channel_post(post)
    assert not b.inline_tracks("concert session",0,channel_only=True)[0]
    with patch.object(b,"check_user_subscription",return_value=False):
        for who in (876,877):
            b.inline_music(Obj(id="channel",query="live session",from_user=Obj(id=who),offset=""))
            results=api.answer_inline_query.call_args.args[1]
            assert len(results)==1 and json.loads(results[0].to_json())["audio_file_id"]=="channel-result"
            assert api.answer_inline_query.call_args.kwargs["button"] is None
        b.inline_music(Obj(id="empty",query="",from_user=Obj(id=881),offset=""))
        visible={json.loads(r.to_json())["audio_file_id"] for r in api.answer_inline_query.call_args.args[1]}
        assert "channel-result" in visible and "right" not in visible and "sample" not in visible
    api.send_audio.side_effect=None
    api.send_audio.reset_mock()
    api.send_audio.return_value=Obj(audio=recording("opennew","channel-new"))
    for who in (876,877):
        b.index_sent_audio(Obj(chat=Obj(id=who,type="private"),audio=recording("opennew","orig")),open_url="https://example.invalid/opennew.mp3")
        b.index_sent_audio(Obj(chat=Obj(id=who,type="private"),audio=recording("privateuser","privateid")))
    api.send_audio.assert_called_once_with(channel.id,"orig",disable_notification=True,timeout=30)
    assert shared_id("opennew")=="channel-new"
    assert not b.inline_tracks("privateuser",0,channel_only=True)[0]
    print("Non-admin channel posts, edits, public inline audio and private isolation OK")
