import streamlit as st
import pandas as pd
import datetime
import altair as alt
import pulp
from supabase import create_client, Client

# --- Supabase初期化 ---
url: str = st.secrets["URL"]
key: str = st.secrets["KEY"]
supabase: Client = create_client(url, key)

st.set_page_config(page_title="塾シフト管理", layout="wide")

# --- データ操作用関数 ---
def load_data():
    ins_res = supabase.table("instructors").select("name").execute()
    teachers = [row['name'] for row in ins_res.data]
    
    slot_res = supabase.table("slots").select("*").order("date").execute()
    slots_df = pd.DataFrame(slot_res.data)
    
    avail_res = supabase.table("availability").select("*").execute()
    
    return teachers, slots_df, avail_res.data

def save_to_supabase(teachers, slots_df, check_df, start_date, end_date):
    try:
        with st.spinner("データベースに保存しています..."):
            # 1. 講師リストの保存・削除
            if teachers:
                ins_records = [{"name": t} for t in teachers]
                supabase.table("instructors").upsert(ins_records, on_conflict="name").execute()
                
            res_ins = supabase.table("instructors").select("name").execute()
            db_teachers = [row['name'] for row in res_ins.data]
            teachers_to_delete = [t for t in db_teachers if t not in teachers]
            
            for t in teachers_to_delete:
                supabase.table("availability").delete().eq("instructor_name", t).execute()
                supabase.table("instructors").delete().eq("name", t).execute()

            # 2. スロット定義の一括保存
            valid_slots_df = slots_df.dropna(subset=['日付', '曜日', 'コマ名']).copy()
            valid_slot_ids = []
            slot_records = []
            
            for _, row in valid_slots_df.iterrows():
                date_str = str(row['日付']).strip()
                day_str = str(row['曜日']).strip()
                koma_str = str(row['コマ名']).strip()
                if not date_str or not day_str or not koma_str:
                    continue
                    
                s_id = f"{date_str}({day_str})_{koma_str}"
                valid_slot_ids.append(s_id)
                req_p = int(row['必要人数']) if pd.notna(row['必要人数']) else 1
                
                slot_records.append({
                    "slot_id": s_id,
                    "date": date_str, 
                    "day": day_str,
                    "slot_name": koma_str,
                    "req_people": req_p
                })
            
            if slot_records:
                supabase.table("slots").upsert(slot_records, on_conflict="slot_id").execute()
            
            # 3. 出勤可能状況の一括保存
            avail_records = []
            true_count = 0
            
            for s_id in valid_slot_ids:
                for t in teachers:
                    is_avail = False
                    if s_id in check_df.index and t in check_df.columns:
                        val = check_df.loc[s_id, t]
                        if isinstance(val, pd.Series):
                            val = val.iloc[0]
                        is_avail = bool(val) if pd.notna(val) else False
                    
                    if is_avail:
                        true_count += 1
                        
                    avail_records.append({
                        "instructor_name": t,
                        "slot_id": s_id,
                        "is_available": is_avail
                    })
                    
            if avail_records:
                supabase.table("availability").upsert(avail_records, on_conflict="instructor_name,slot_id").execute()

            # 4. 画面上で削除されたコマをDBからも削除する
            res = supabase.table("slots").select("slot_id").gte("date", str(start_date)).lte("date", str(end_date)).execute()
            db_slot_ids = [row['slot_id'] for row in res.data]
            slots_to_delete = [s_id for s_id in db_slot_ids if s_id not in valid_slot_ids]
            
            for s_id in slots_to_delete:
                supabase.table("availability").delete().eq("slot_id", s_id).execute()
                supabase.table("slots").delete().eq("slot_id", s_id).execute()
            
            for key in ["slot_definition", "availability_df", "prev_slots", "prev_teachers"]:
                if key in st.session_state:
                    del st.session_state[key]
            
            st.session_state["save_msg"] = f"✅ 設定を保存しました！（講師: {len(teachers)}名 / コマ: {len(slot_records)}件 / 出勤可能チェック: {true_count}件）"
            st.rerun()

    except Exception as e:
        st.error(f"❌ 保存中にエラーが発生しました: {e}")

# 🌟【新機能】チェックボックス変更時の自動保存コールバック関数
def auto_save_availability():
    if "avail_editor" not in st.session_state or "availability_df" not in st.session_state:
        return
        
    edits = st.session_state["avail_editor"].get("edited_rows", {})
    if not edits:
        return
        
    df = st.session_state.availability_df
    records_to_upsert = []
    
    # 変更された行（row_idx）と列（teacher_name）だけを抽出
    for row_idx_str, changed_cols in edits.items():
        row_idx = int(row_idx_str)
        if row_idx < len(df):
            s_id = df.index[row_idx]
            for t_name, new_val in changed_cols.items():
                if t_name in df.columns:
                    # セッション内の表データも最新値に更新しておく
                    df.at[s_id, t_name] = bool(new_val)
                    records_to_upsert.append({
                        "instructor_name": t_name,
                        "slot_id": s_id,
                        "is_available": bool(new_val)
                    })
                    
    if records_to_upsert:
        try:
            # 念のため該当の講師・コマがDBに存在しない場合のエラーを防ぐため講師名もupsert
            t_names = list({r["instructor_name"] for r in records_to_upsert})
            supabase.table("instructors").upsert([{"name": t} for t in t_names], on_conflict="name").execute()
            
            # 変更されたマスだけをSupabaseへ自動保存
            supabase.table("availability").upsert(records_to_upsert, on_conflict="instructor_name,slot_id").execute()
            st.toast("✅ チェック内容を自動保存しました", icon="💾")
        except Exception as e:
            st.error(f"❌ 自動保存に失敗しました（先に「設定を保存」を押してコマをDBに登録してください）: {e}")

# --- メイン UI ---
st.title("📅 塾シフト管理")

loaded_teachers, loaded_slots, loaded_avail = load_data()

with st.sidebar:
    st.header("1. 講師設定")
    default_t = ", ".join(loaded_teachers) if loaded_teachers else "田中, 佐藤, 鈴木, 高橋, 伊藤"
    teachers_input = st.text_area("講師名（カンマ区切り）", default_t)
    teachers = [t.strip() for t in teachers_input.split(",") if t.strip()]

# --- 2. コマの設定 ---
st.subheader("2. コマの設定")

col_date1, col_date2 = st.columns(2)
with col_date1:
    start_date = st.date_input("開始日", value=datetime.date.today(), key="start_date")
    req_weekday = st.number_input("平日の必要人数（基本生成用）", min_value=1, value=1)
with col_date2:
    end_date = st.date_input("終了日", value=datetime.date.today() + datetime.timedelta(days=30), key="end_date")
    req_sat = st.number_input("土曜の必要人数（基本生成用）", min_value=1, value=2)

if not loaded_slots.empty:
    loaded_slots['date'] = pd.to_datetime(loaded_slots['date']).dt.date
    filtered_slots = loaded_slots[(loaded_slots['date'] >= start_date) & (loaded_slots['date'] <= end_date)]
else:
    filtered_slots = pd.DataFrame()

dates_changed = False
if st.session_state.get('view_start') != start_date or st.session_state.get('view_end') != end_date:
    dates_changed = True
    st.session_state['view_start'] = start_date
    st.session_state['view_end'] = end_date

if dates_changed or 'slot_definition' not in st.session_state:
    if not filtered_slots.empty:
        st.session_state.slot_definition = filtered_slots.rename(columns={
            "date": "日付", "day": "曜日", "slot_name": "コマ名", "req_people": "必要人数"
        }).drop(columns=["id", "slot_id"], errors="ignore")
    else:
        if 'slot_definition' in st.session_state:
            del st.session_state['slot_definition']

# 1. 基本コマの自動生成（上書き）
if st.button("期間内の基本コマを自動生成（※現在の表は上書きされます）"):
    date_range = pd.date_range(start=start_date, end=end_date)
    default_slots = []
    for d in date_range:
        day_name = d.strftime("%a")
        num_slots = 0
        current_req = 1
        if day_name in ["Wed", "Thu", "Fri"]:
            num_slots = 2
            current_req = req_weekday
        elif day_name == "Sat":
            num_slots = 3
            current_req = req_sat
            
        for i in range(num_slots):
            default_slots.append({
                "日付": d.strftime("%Y-%m-%d"),
                "曜日": day_name,
                "コマ名": f"第{i+1}コマ",
                "必要人数": current_req
            })
    st.session_state.slot_definition = pd.DataFrame(default_slots)
    if 'availability_df' in st.session_state:
        del st.session_state['availability_df']

# 2. 曜日を指定してコマを一括追加する機能
with st.expander("➕ 曜日を指定してコマを一括追加する（現在の表に追加されます）"):
    dow_map = {"月": "Mon", "火": "Tue", "水": "Wed", "木": "Thu", "金": "Fri", "土": "Sat", "日": "Sun"}
    selected_dows_jp = st.multiselect("追加する曜日を選択（複数選択可）", list(dow_map.keys()), default=["火"])
    
    c_add1, c_add2 = st.columns(2)
    with c_add1:
        add_num_slots = st.number_input("1日あたりのコマ数（第1〜第Nコマ）", min_value=1, max_value=10, value=2)
    with c_add2:
        add_req_people = st.number_input("必要人数", min_value=1, value=1, key="add_req_input")
        
    if st.button("指定した曜日のコマを表に追加"):
        if not selected_dows_jp:
            st.warning("⚠️ 曜日を1つ以上選択してください。")
        else:
            target_dows = [dow_map[k] for k in selected_dows_jp]
            date_range = pd.date_range(start=start_date, end=end_date)
            new_slots = []
            for d in date_range:
                day_name = d.strftime("%a")
                if day_name in target_dows:
                    for i in range(add_num_slots):
                        new_slots.append({
                            "日付": d.strftime("%Y-%m-%d"),
                            "曜日": day_name,
                            "コマ名": f"第{i+1}コマ",
                            "必要人数": add_req_people
                        })
            
            if new_slots:
                new_df = pd.DataFrame(new_slots)
                if 'slot_definition' in st.session_state and not st.session_state.slot_definition.empty:
                    existing_df = st.session_state.slot_definition.copy()
                    existing_df['日付'] = existing_df['日付'].astype(str)
                    combined_df = pd.concat([existing_df, new_df], ignore_index=True)
                    combined_df = combined_df.drop_duplicates(subset=["日付", "コマ名"], keep="first")
                    st.session_state.slot_definition = combined_df
                else:
                    st.session_state.slot_definition = new_df
                
                st.success("✅ 指定した曜日のコマを表に追加しました！")
                st.rerun()
            else:
                st.info("指定された期間内に該当する曜日がありませんでした。")

if 'slot_definition' in st.session_state and not st.session_state.slot_definition.empty:
    st.session_state.slot_definition['日付'] = st.session_state.slot_definition['日付'].astype(str)
    st.session_state.slot_definition = st.session_state.slot_definition.sort_values(by=["日付", "コマ名"]).reset_index(drop=True)
    
    edited_slots = st.data_editor(st.session_state.slot_definition, num_rows="dynamic", key="slot_editor")
    
    valid_edited = edited_slots.dropna(subset=['日付', '曜日', 'コマ名'])
    unique_slots = [f"{str(r['日付']).strip()}({str(r['曜日']).strip()})_{str(r['コマ名']).strip()}" for _, r in valid_edited.iterrows()]
else:
    st.info("上のボタンを押してコマを生成するか、曜日を指定してコマを追加してください。")
    st.stop()

# --- 3. 出勤可能チェック ---
st.subheader("3. 出勤可能チェック")
st.caption("※チェックを入れると自動でデータベースに保存されます（新しくコマを追加・変更した場合は下の「設定を保存」を一度押してください）。")

if 'availability_df' not in st.session_state or st.session_state.get('prev_slots') != unique_slots or st.session_state.get('prev_teachers') != teachers:
    df = pd.DataFrame(False, index=unique_slots, columns=teachers)
    for item in loaded_avail:
        if item['slot_id'] in df.index and item['instructor_name'] in df.columns:
            df.at[item['slot_id'], item['instructor_name']] = bool(item['is_available'])
    st.session_state.availability_df = df
    st.session_state.prev_slots = unique_slots
    st.session_state.prev_teachers = teachers

# 🌟 on_change を設定してチェック時に自動保存を発火
check_df = st.data_editor(
    st.session_state.availability_df,
    use_container_width=True,
    key="avail_editor",
    on_change=auto_save_availability
)

if st.button("講師・コマの設定と全チェック内容をデータベースに保存する", type="primary"):
    save_to_supabase(teachers, edited_slots, check_df, start_date, end_date)

if st.session_state.get("save_msg"):
    st.success(st.session_state["save_msg"])
    del st.session_state["save_msg"]

# --- 4. シフト自動割り振り ---
st.subheader("4. シフト自動割り振り")
if st.button("シフトを自動生成する"):
    try:
        prob = pulp.LpProblem("Slot_Based_Balancing", pulp.LpMinimize)
        
        x = pulp.LpVariable.dicts("slot_assign", (teachers, unique_slots), cat=pulp.LpBinary)
        shortage = pulp.LpVariable.dicts("shortage", unique_slots, lowBound=0, cat=pulp.LpInteger)
        total_assign = {t: pulp.lpSum([x[t][s] for s in unique_slots]) for t in teachers}
        
        max_s = pulp.LpVariable("max_s", lowBound=0)
        min_s = pulp.LpVariable("min_s", lowBound=0)
        
        slots_by_date = {}
        for s in unique_slots:
            date_part = s.split("_")[0]
            if date_part not in slots_by_date:
                slots_by_date[date_part] = []
            slots_by_date[date_part].append(s)

        switch_vars = []
        for date, slots in slots_by_date.items():
            sorted_slots = sorted(slots)
            for i in range(len(sorted_slots) - 1):
                s1 = sorted_slots[i]
                s2 = sorted_slots[i+1]
                for t in teachers:
                    w = pulp.LpVariable(f"switch_{t}_{s1}_{s2}", lowBound=0, cat=pulp.LpContinuous)
                    prob += w >= x[t][s1] - x[t][s2]
                    prob += w >= x[t][s2] - x[t][s1]
                    switch_vars.append(w)

        slots_by_dow = {}
        for s in unique_slots:
            dow = s.split("(")[1].split(")")[0]
            if dow not in slots_by_dow:
                slots_by_dow[dow] = []
            slots_by_dow[dow].append(s)

        max_dow_vars = []
        for t in teachers:
            max_dow_t = pulp.LpVariable(f"max_dow_{t}", lowBound=0)
            max_dow_vars.append(max_dow_t)
            for dow, slots_in_dow in slots_by_dow.items():
                prob += max_dow_t >= pulp.lpSum([x[t][s] for s in slots_in_dow])

        fairness_violation = pulp.LpVariable("fairness_violation", lowBound=0)
        prob += fairness_violation >= (max_s - min_s) - 2
        
        prob += (
            100000 * pulp.lpSum([shortage[s] for s in unique_slots])
            + 10000 * fairness_violation
            + 100 * pulp.lpSum(switch_vars)
            + 10 * pulp.lpSum(max_dow_vars)
            + 1 * (max_s - min_s)
        )
        for idx, s_id in enumerate(unique_slots):
            req_people = int(valid_edited.iloc[idx]['必要人数'])
            prob += pulp.lpSum([x[t][s_id] for t in teachers]) + shortage[s_id] == req_people
            
            for t in teachers:
                if not check_df.loc[s_id, t]:
                    prob += x[t][s_id] == 0
                    
        for t in teachers:
            prob += total_assign[t] <= max_s
            prob += total_assign[t] >= min_s

        prob.solve(pulp.PULP_CBC_CMD(msg=0))

        if pulp.LpStatus[prob.status] == 'Optimal':
            total_short_count = sum(pulp.value(shortage[s]) for s in unique_slots)

            if total_short_count > 0:
                st.error(f"⚠️ 人が足りず、完璧なシフトが組めませんでした。（全体で {int(total_short_count)} 人分不足）")
                problem_list = [{"不足しているコマ": s, "足りない人数": int(pulp.value(shortage[s]))} for s in unique_slots if pulp.value(shortage[s]) > 0]
                st.warning("以下のコマの出勤可能者を増やすか、必要人数を減らして再度実行してください。")
                st.table(pd.DataFrame(problem_list))
            else:
                st.success("✨ 最適化が完了しました。全てのコマが埋まりました！")
            
            color_palette = ["#FF4B4B", "#0068C9", "#00C250", "#FF8700", "#6D3FC0", "#D45B90", "#29B09D"]
            teacher_colors = {t: color_palette[i % len(color_palette)] for i, t in enumerate(teachers)}

            res_list = []
            for s_id in unique_slots:
                date_part = s_id.split("_")[0]
                koma_part = s_id.split("_")[1]
                
                assigned = [t for t in teachers if pulp.value(x[t][s_id]) == 1]
                short_val = int(pulp.value(shortage[s_id]))
                
                colored_assigned = [f'<span style="color:{teacher_colors[t]}; font-weight:bold;">{t}</span>' for t in assigned]
                
                if short_val > 0:
                    assigned_str = "<br>".join(colored_assigned) + f'<br><span style="color:red; font-size:0.8em;">🚨あと{short_val}人不足</span>'
                else:
                    assigned_str = "<br>".join(colored_assigned) if colored_assigned else '<span style="color:#ccc;">なし</span>'
                    
                res_list.append({"日付": date_part, "コマ": koma_part, "担当": assigned_str})
            
            res_df = pd.DataFrame(res_list)
            pivot_df = res_df.pivot(index="コマ", columns="日付", values="担当").fillna("")
            pivot_df = pivot_df.sort_index() 
            
            teacher_shifts = []
            for t in teachers:
                assigned_slots = []
                for s_id in unique_slots:
                    if pulp.value(x[t][s_id]) == 1:
                        display_name = s_id.replace("_", " ")
                        assigned_slots.append(display_name)
                
                assigned_slots = sorted(assigned_slots)
                slots_str = "<br>".join(assigned_slots) if assigned_slots else '<span style="color:#ccc;">担当なし</span>'
                t_colored = f'<span style="color:{teacher_colors[t]}; font-weight:bold;">{t}</span>'
                teacher_shifts.append({"講師": t_colored, "担当コマ一覧": slots_str})
                
            t_shifts_df = pd.DataFrame(teacher_shifts)
            
            css_style = (
                "<style>"
                ".shift-table { width: 100%; border-collapse: collapse; text-align: center; margin-bottom: 30px;}"
                ".shift-table th { background-color: #f0f2f6; padding: 10px; border: 1px solid #ddd; white-space: nowrap; }"
                ".shift-table td { padding: 10px; border: 1px solid #ddd; vertical-align: top; }"
                ".teacher-table { width: 100%; border-collapse: collapse; text-align: left; margin-bottom: 30px;}"
                ".teacher-table th { background-color: #f0f2f6; padding: 10px; border: 1px solid #ddd; white-space: nowrap; text-align: center; }"
                ".teacher-table td { padding: 10px; border: 1px solid #ddd; vertical-align: top; }"
                "</style>"
            )
            st.markdown(css_style, unsafe_allow_html=True)

            st.subheader("📅 カレンダー風シフト表")
            html_table = pivot_df.to_html(escape=False, classes="shift-table")
            st.markdown(html_table, unsafe_allow_html=True)
            
            c1, c2 = st.columns([1, 1])
            with c1:
                st.subheader("📊 講師ごとの出勤数")
                final_counts = {t: int(sum(pulp.value(x[t][s]) for s in unique_slots)) for t in teachers}
                chart_df = pd.DataFrame({"講師": list(final_counts.keys()), "出勤コマ数": list(final_counts.values())})
                
                chart = alt.Chart(chart_df).mark_bar().encode(
                    x=alt.X('講師:N', title='', axis=alt.Axis(labelAngle=0)),
                    y=alt.Y('出勤コマ数:Q', title='出勤コマ数', axis=alt.Axis(tickMinStep=1)),
                    color=alt.Color('講師:N', scale=alt.Scale(domain=list(teacher_colors.keys()), range=list(teacher_colors.values())), legend=None)
                ).properties(height=300)
                
                st.altair_chart(chart, use_container_width=True)
                
                for t, v in final_counts.items():
                    st.markdown(f'<span style="color:{teacher_colors[t]}; font-weight:bold;">{t}</span>: {v}コマ', unsafe_allow_html=True)
                    
            with c2:
                st.subheader("👤 講師ごとの担当コマ一覧")
                html_teacher_table = t_shifts_df.to_html(escape=False, classes="teacher-table", index=False)
                st.markdown(html_teacher_table, unsafe_allow_html=True)
                
        else:
            st.error("計算中に予期せぬエラーが発生しました。")
            
    except Exception as e:
        st.error(f"シフト生成中にエラーが発生しました: {e}")
