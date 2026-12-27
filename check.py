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
    assert api.send_photo.call_args.kwargs["caption"]==b.WELCOME_TEXT_HTML
    msg.text="/help"
    b.send_welcome(msg)
    assert api.send_photo.call_args.args[1].name.endswith("guide.png")
    b.handle_sub_check_callback(Obj(id="a",message=msg,from_user=owner))
    assert api.send_photo.call_count==3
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
    b.send_downloaded_song(1,2,item)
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
    assert json.loads(api.answer_inline_query.call_args.args[1][0].to_json())["type"]=="article"
    with patch.object(b,"check_user_subscription",return_value=False):
        b.inline_music(Obj(id="blocked",query="вечер",from_user=Obj(id=55),offset=""))
        assert json.loads(api.answer_inline_query.call_args.args[1][0].to_json())["type"]=="article"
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
