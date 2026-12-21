-- Belote Coinchée : comptes (username unique) + historique des parties,
-- pour les joueurs connectés ET les invités anonymes.
--
-- Aligne la base sur ce que fait auth.js. Idempotent : peut être rejoué.
--
-- Modèle :
--   * players       : 1 ligne par compte (username unique, email, auth_user_id),
--                     créée automatiquement par un trigger à l'inscription.
--   * game_history  : 1 ligne par partie terminée ET par joueur humain qui
--                     l'enregistre. user_id = compte connecté, ou null pour un
--                     invité (player_id = "anon_<uuid>" généré par le navigateur).
--
-- Fonctions exposées au navigateur (clé anon) :
--   * username_available(username)      -> bool  (inscription)
--   * email_for_username(username)      -> text  (connexion par username)
--   * claim_anonymous_games(anon_id)    -> int   (rattache les parties jouées
--                                                  en invité au compte connecté)

-- ------------------------------------------------------------------
-- players
-- ------------------------------------------------------------------
create table if not exists public.players (
  id uuid primary key default gen_random_uuid(),
  username text unique not null,
  email text unique,
  auth_user_id uuid references auth.users on delete cascade,
  created_at timestamptz not null default now()
);
alter table public.players add column if not exists email text;
alter table public.players alter column email drop not null;

alter table public.players drop constraint if exists players_auth_user_id_fkey;
alter table public.players
  add constraint players_auth_user_id_fkey
  foreign key (auth_user_id) references auth.users (id) on delete cascade;

create unique index if not exists players_auth_user_uidx
  on public.players (auth_user_id);
create unique index if not exists players_username_lower_uidx
  on public.players (lower(username));

alter table public.players enable row level security;

drop policy if exists "players_select_own" on public.players;
create policy "players_select_own" on public.players
  for select to authenticated using ((select auth.uid()) = auth_user_id);

-- Plus d'insertion directe depuis le navigateur : le trigger s'en charge
-- (fonctionne aussi quand la confirmation email est activée, sans session).
drop policy if exists "players_insert_own" on public.players;

revoke all on table public.players from anon, authenticated;
grant select on table public.players to authenticated;

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  wanted text := nullif(btrim(new.raw_user_meta_data ->> 'username'), '');
begin
  if wanted is not null then
    insert into public.players (username, email, auth_user_id)
    values (wanted, new.email, new.id);
  end if;
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- Garde l'email de players synchronisé si l'utilisateur le change.
create or replace function public.handle_user_email_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.players set email = new.email where auth_user_id = new.id;
  return new;
end;
$$;

drop trigger if exists on_auth_user_email_changed on auth.users;
create trigger on_auth_user_email_changed
  after update of email on auth.users
  for each row when (old.email is distinct from new.email)
  execute function public.handle_user_email_change();

create or replace function public.username_available(p_username text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select not exists (
    select 1 from public.players where lower(username) = lower(btrim(p_username))
  );
$$;

create or replace function public.email_for_username(p_username text)
returns text
language sql
stable
security definer
set search_path = ''
as $$
  select email from public.players
  where lower(username) = lower(btrim(p_username))
  limit 1;
$$;

revoke all on function public.handle_new_user() from public, anon, authenticated;
revoke all on function public.handle_user_email_change() from public, anon, authenticated;
revoke all on function public.username_available(text) from public;
revoke all on function public.email_for_username(text) from public;
grant execute on function public.username_available(text) to anon, authenticated;
grant execute on function public.email_for_username(text) to anon, authenticated;

-- ------------------------------------------------------------------
-- game_history
-- ------------------------------------------------------------------
create table if not exists public.game_history (
  id uuid primary key default gen_random_uuid(),
  user_id uuid references auth.users on delete cascade,
  player_id text not null,
  room_code text,
  host_player_id text,
  seat1 text,
  seat2 text,
  seat3 text,
  seat4 text,
  score_a integer not null default 0,
  score_b integer not null default 0,
  winner_team smallint,
  played_at timestamptz not null default now(),
  game_data jsonb
);

alter table public.game_history alter column room_code drop not null;
alter table public.game_history add column if not exists game_id text;
alter table public.game_history add column if not exists target_score integer not null default 0;
alter table public.game_history add column if not exists donne_count integer not null default 0;
alter table public.game_history add column if not exists my_seat smallint;
alter table public.game_history add column if not exists my_team smallint;

-- La table est vide à la création de cette migration ; sécurité si elle ne
-- l'est plus : on remplit game_id avant de le rendre obligatoire.
update public.game_history set game_id = id::text where game_id is null;
alter table public.game_history alter column game_id set not null;

alter table public.game_history drop constraint if exists game_history_user_id_fkey;
alter table public.game_history
  add constraint game_history_user_id_fkey
  foreign key (user_id) references auth.users (id) on delete cascade;

alter table public.game_history drop constraint if exists game_history_player_game_key;
alter table public.game_history
  add constraint game_history_player_game_key unique (player_id, game_id);

alter table public.game_history drop constraint if exists game_history_winner_team_check;
alter table public.game_history
  add constraint game_history_winner_team_check check (winner_team in (0, 1));
alter table public.game_history drop constraint if exists game_history_my_team_check;
alter table public.game_history
  add constraint game_history_my_team_check check (my_team is null or my_team in (0, 1));
alter table public.game_history drop constraint if exists game_history_my_seat_check;
alter table public.game_history
  add constraint game_history_my_seat_check check (my_seat is null or my_seat between 0 and 3);

create index if not exists game_history_user_played_idx
  on public.game_history (user_id, played_at desc);
create index if not exists game_history_player_played_idx
  on public.game_history (player_id, played_at desc);

alter table public.game_history enable row level security;

drop policy if exists "game_history_select_own" on public.game_history;
create policy "game_history_select_own" on public.game_history
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "game_history_insert_own" on public.game_history;
create policy "game_history_insert_own" on public.game_history
  for insert to authenticated
  with check ((select auth.uid()) = user_id);

-- Invité : insertion seule, jamais de lecture. Il ne peut pas usurper un
-- compte (user_id doit être null) et son player_id est un id anonyme.
drop policy if exists "game_history_insert_anon" on public.game_history;
create policy "game_history_insert_anon" on public.game_history
  for insert to anon
  with check (user_id is null and player_id like 'anon\_%');

revoke all on table public.game_history from anon, authenticated;
grant select, insert on table public.game_history to authenticated;
grant insert on table public.game_history to anon;

-- Rattache au compte connecté les parties jouées en invité sur cet appareil.
-- L'id anonyme est un UUID aléatoire connu du seul navigateur qui l'a créé.
create or replace function public.claim_anonymous_games(p_anon_id text)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := auth.uid();
  claimed integer;
begin
  if uid is null or p_anon_id is null or p_anon_id not like 'anon\_%' then
    return 0;
  end if;
  update public.game_history g
     set user_id = uid
   where g.player_id = p_anon_id
     and g.user_id is null;
  get diagnostics claimed = row_count;
  return claimed;
end;
$$;

revoke all on function public.claim_anonymous_games(text) from public, anon;
grant execute on function public.claim_anonymous_games(text) to authenticated;

-- ------------------------------------------------------------------
-- BeloElo : classement des bots et des comptes humains
-- ------------------------------------------------------------------
create table if not exists public.beloelo_players (
  player_key text primary key,
  kind text not null check (kind in ('bot', 'human')),
  bot_id text,
  user_id uuid references auth.users (id) on delete cascade,
  rating double precision not null default 1500,
  games integer not null default 0 check (games >= 0),
  updated_at timestamptz not null default now(),
  constraint beloelo_players_identity_check check (
    (kind = 'bot' and bot_id is not null and user_id is null) or
    (kind = 'human' and user_id is not null and bot_id is null)
  )
);

create unique index if not exists beloelo_players_bot_id_uidx
  on public.beloelo_players (bot_id) where bot_id is not null;
create unique index if not exists beloelo_players_user_id_uidx
  on public.beloelo_players (user_id) where user_id is not null;

create table if not exists public.beloelo_pairs (
  player_a text not null references public.beloelo_players (player_key) on delete cascade,
  player_b text not null references public.beloelo_players (player_key) on delete cascade,
  bonus double precision not null default 0,
  games integer not null default 0 check (games >= 0),
  primary key (player_a, player_b),
  constraint beloelo_pairs_order_check check (player_a <= player_b)
);

create table if not exists public.beloelo_games (
  game_id text primary key,
  applied_at timestamptz not null default now()
);

insert into public.beloelo_players (player_key, kind, bot_id, rating, games)
values
  ('bot:spark', 'bot', 'spark', 968.14, 20105),
  ('bot:spark_v1', 'bot', 'spark_v1', 1066.51, 20001),
  ('bot:spark_v2', 'bot', 'spark_v2', 1128.93, 20084),
  ('bot:spark_v3', 'bot', 'spark_v3', 1173.91, 20005),
  ('bot:brooklyn_v1', 'bot', 'brooklyn_v1', 1121.97, 20117),
  ('bot:brooklyn_v2', 'bot', 'brooklyn_v2', 1053.91, 20081),
  ('bot:brooklyn_v3', 'bot', 'brooklyn_v3', 1269.53, 20094),
  ('bot:brooklyn_v4', 'bot', 'brooklyn_v4', 1164.53, 20029),
  ('bot:brooklyn_v5', 'bot', 'brooklyn_v5', 1142.53, 20010),
  ('bot:neuro_v1', 'bot', 'neuro_v1', 1392.54, 20088),
  ('bot:neuro_v2', 'bot', 'neuro_v2', 1475.45, 20058),
  ('bot:neuro_v3', 'bot', 'neuro_v3', 2120.20, 20126),
  ('bot:heuristic', 'bot', 'heuristic', 941.57, 20133),
  ('bot:random', 'bot', 'random', -575.05, 20004)
on conflict (player_key) do nothing;

alter table public.beloelo_players enable row level security;
alter table public.beloelo_pairs enable row level security;
alter table public.beloelo_games enable row level security;

drop policy if exists "beloelo_players_select_bots" on public.beloelo_players;
create policy "beloelo_players_select_bots" on public.beloelo_players
  for select to anon, authenticated using (kind = 'bot');

drop policy if exists "beloelo_players_select_own" on public.beloelo_players;
create policy "beloelo_players_select_own" on public.beloelo_players
  for select to authenticated
  using (kind = 'human' and user_id = (select auth.uid()));

revoke all on table public.beloelo_players from anon, authenticated;
grant select on table public.beloelo_players to anon, authenticated;

revoke all on table public.beloelo_pairs from anon, authenticated;
revoke all on table public.beloelo_games from anon, authenticated;

create or replace function public.beloelo_apply_game(
  p_game_id text,
  p_participants jsonb,
  p_score_a numeric,
  p_score_b numeric
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_game_id text := btrim(coalesce(p_game_id, ''));
  v_score_a double precision;
  v_score_b double precision;
  v_uid uuid := auth.uid();
  v_kinds text[] := array[]::text[];
  v_keys text[] := array[]::text[];
  v_persistent boolean[] := array[]::boolean[];
  v_ratings double precision[] := array[]::double precision[];
  v_games integer[] := array[]::integer[];
  v_persistent_keys text[] := array[]::text[];
  v_rating_map jsonb := '{}'::jsonb;
  v_games_map jsonb := '{}'::jsonb;
  v_change_map jsonb := '{}'::jsonb;
  v_seat_changes double precision[] := array[0.0, 0.0, 0.0, 0.0];
  v_team_rating double precision[] := array[]::double precision[];
  v_team_pair_ok boolean[] := array[]::boolean[];
  v_team_pa text[] := array[]::text[];
  v_team_pb text[] := array[]::text[];
  v_pa text[] := array[]::text[];
  v_pb text[] := array[]::text[];
  v_pgain double precision[] := array[]::double precision[];
  v_pair_count integer := 0;
  v_human_ids uuid[] := array[]::uuid[];
  v_elem jsonb;
  v_kind text;
  v_bot_id text;
  v_user_text text;
  v_user_id uuid;
  v_key text;
  v_pa_key text;
  v_pb_key text;
  v_inserted text;
  v_i integer;
  v_j integer;
  v_scan integer;
  v_team integer;
  v_idx integer;
  v_r double precision;
  v_g integer;
  v_a double precision;
  v_b double precision;
  v_bonus double precision;
  v_e double precision;
  v_w double precision;
  v_m double precision;
  v_delta double precision;
  v_k double precision;
  v_seat_delta double precision;
begin
  if v_game_id = '' or length(v_game_id) > 128 then
    raise exception 'identifiant de partie invalide' using errcode = '22023';
  end if;
  if p_participants is null or jsonb_typeof(p_participants) <> 'array'
     or jsonb_array_length(p_participants) <> 4 then
    raise exception 'la partie doit avoir exactement 4 participants' using errcode = '22023';
  end if;
  if p_score_a is null or p_score_b is null or p_score_a < 0 or p_score_b < 0 then
    raise exception 'scores de partie invalides' using errcode = '22023';
  end if;
  v_score_a := p_score_a::double precision;
  v_score_b := p_score_b::double precision;

  for v_i in 0..3 loop
    v_elem := p_participants -> v_i;
    if v_elem is null or jsonb_typeof(v_elem) <> 'object' then
      raise exception 'participant invalide au siège %', v_i using errcode = '22023';
    end if;
    v_kind := lower(btrim(coalesce(v_elem ->> 'kind', '')));
    if v_kind = 'bot' then
      v_bot_id := btrim(coalesce(v_elem ->> 'bot_id', ''));
      if v_bot_id = '' or length(v_bot_id) > 100 then
        raise exception 'identifiant de bot invalide au siège %', v_i using errcode = '22023';
      end if;
      v_kinds := array_append(v_kinds, 'bot');
      v_keys := array_append(v_keys, 'bot:' || v_bot_id);
      v_persistent := array_append(v_persistent, true);
    elsif v_kind = 'human' then
      v_user_text := btrim(coalesce(v_elem ->> 'user_id', ''));
      if v_user_text !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        raise exception 'identifiant de compte invalide au siège %', v_i using errcode = '22023';
      end if;
      v_user_id := v_user_text::uuid;
      v_human_ids := array_append(v_human_ids, v_user_id);
      v_kinds := array_append(v_kinds, 'human');
      v_keys := array_append(v_keys, 'user:' || v_user_id::text);
      v_persistent := array_append(v_persistent, true);
    elsif v_kind = 'guest' then
      v_kinds := array_append(v_kinds, 'guest');
      v_keys := array_append(v_keys, 'guest:' || v_i::text);
      v_persistent := array_append(v_persistent, false);
    else
      raise exception 'type de participant invalide au siège %', v_i using errcode = '22023';
    end if;
  end loop;

  if cardinality(v_human_ids) > 0 then
    if v_uid is null or not (v_uid = any(v_human_ids)) then
      raise exception 'appelant non autorisé pour cette partie' using errcode = '42501';
    end if;
  end if;

  insert into public.beloelo_games (game_id)
  values (v_game_id)
  on conflict (game_id) do nothing
  returning game_id into v_inserted;
  if v_inserted is null then
    return jsonb_build_object(
      'applied', false,
      'ratings', '{}'::jsonb,
      'changes', '{}'::jsonb,
      'games', '{}'::jsonb
    );
  end if;

  for v_i in 1..4 loop
    if v_persistent[v_i] then
      v_key := v_keys[v_i];
      if not (v_key = any(v_persistent_keys)) then
        v_persistent_keys := array_append(v_persistent_keys, v_key);
        select rating, games into v_r, v_g
          from public.beloelo_players
         where player_key = v_key;
        if not found then
          if v_kinds[v_i] = 'bot' then
            insert into public.beloelo_players (player_key, kind, bot_id, rating, games)
            values (v_key, 'bot', substring(v_key from 5), 1500, 0)
            on conflict (player_key) do nothing;
          else
            insert into public.beloelo_players (player_key, kind, user_id, rating, games)
            values (v_key, 'human', substring(v_key from 6)::uuid, 1500, 0)
            on conflict (player_key) do nothing;
          end if;
          select rating, games into v_r, v_g
            from public.beloelo_players
           where player_key = v_key;
        end if;
        v_rating_map := jsonb_set(v_rating_map, array[v_key], to_jsonb(v_r), true);
        v_games_map := jsonb_set(v_games_map, array[v_key], to_jsonb(v_g), true);
        v_change_map := jsonb_set(v_change_map, array[v_key],
                                  to_jsonb(0.0::double precision), true);
      end if;
      v_ratings := array_append(v_ratings, (v_rating_map ->> v_key)::double precision);
      v_games := array_append(v_games, (v_games_map ->> v_key)::integer);
    else
      v_ratings := array_append(v_ratings, 1500.0);
      v_games := array_append(v_games, 0);
    end if;
  end loop;

  for v_team in 1..2 loop
    if v_team = 1 then
      v_i := 1; v_j := 3;
    else
      v_i := 2; v_j := 4;
    end if;
    v_a := 0.5 * (v_ratings[v_i] + v_ratings[v_j]);
    if v_persistent[v_i] and v_persistent[v_j] then
      if v_keys[v_i] <= v_keys[v_j] then
        v_pa_key := v_keys[v_i]; v_pb_key := v_keys[v_j];
      else
        v_pa_key := v_keys[v_j]; v_pb_key := v_keys[v_i];
      end if;
      select bonus into v_bonus
        from public.beloelo_pairs
       where player_a = v_pa_key and player_b = v_pb_key;
      if not found then
        v_bonus := 0.0;
      end if;
      v_a := v_a + greatest(0.0, v_bonus);
      v_team_pair_ok := array_append(v_team_pair_ok, true);
    else
      v_pa_key := v_keys[v_i];
      v_pb_key := v_keys[v_j];
      v_team_pair_ok := array_append(v_team_pair_ok, false);
    end if;
    v_team_pa := array_append(v_team_pa, v_pa_key);
    v_team_pb := array_append(v_team_pb, v_pb_key);
    v_team_rating := array_append(v_team_rating, v_a);
  end loop;

  v_e := 1.0 / (1.0 + power(10.0::double precision,
                            -(v_team_rating[1] - v_team_rating[2]) / 400.0));
  if v_score_a > v_score_b then
    v_w := 1.0;
  elsif v_score_a < v_score_b then
    v_w := 0.0;
  else
    v_w := 0.5;
  end if;
  if v_score_a + v_score_b <= 0 then
    v_m := 0.0;
  else
    v_m := abs(v_score_a - v_score_b) / (v_score_a + v_score_b);
  end if;
  v_delta := v_m * (v_w - v_e);

  v_seat_changes := array[0.0, 0.0, 0.0, 0.0];
  for v_i in 1..4 loop
    if v_persistent[v_i] then
      v_g := v_games[v_i];
      if v_g < 30 then
        v_k := 200.0;
      elsif v_g < 100 then
        v_k := 100.0;
      else
        v_k := 50.0;
      end if;
      if v_i = 1 or v_i = 3 then
        v_seat_delta := v_k * v_delta;
      else
        v_seat_delta := -v_k * v_delta;
      end if;
      v_seat_changes[v_i] := v_seat_delta;
      v_key := v_keys[v_i];
      v_a := coalesce((v_change_map ->> v_key)::double precision, 0.0) + v_seat_delta;
      v_change_map := jsonb_set(v_change_map, array[v_key], to_jsonb(v_a), true);
    else
      v_seat_changes[v_i] := 0.0;
    end if;
  end loop;

  for v_team in 1..2 loop
    if v_team_pair_ok[v_team] then
      if v_team = 1 then
        v_i := 1; v_j := 3;
      else
        v_i := 2; v_j := 4;
      end if;
      v_a := 0.5 * (v_seat_changes[v_i] + v_seat_changes[v_j]);
      v_idx := null;
      if v_pair_count > 0 then
        for v_scan in 1..v_pair_count loop
          if v_pa[v_scan] = v_team_pa[v_team] and v_pb[v_scan] = v_team_pb[v_team] then
            v_idx := v_scan;
            exit;
          end if;
        end loop;
      end if;
      if v_idx is null then
        v_pair_count := v_pair_count + 1;
        v_pa := array_append(v_pa, v_team_pa[v_team]);
        v_pb := array_append(v_pb, v_team_pb[v_team]);
        v_pgain := array_append(v_pgain, v_a);
      else
        v_pgain[v_idx] := v_pgain[v_idx] + v_a;
      end if;
    end if;
  end loop;

  if v_pair_count > 0 then
    for v_idx in 1..v_pair_count loop
      insert into public.beloelo_pairs (player_a, player_b, bonus, games)
      values (v_pa[v_idx], v_pb[v_idx], v_pgain[v_idx], 1)
      on conflict (player_a, player_b) do update
        set bonus = public.beloelo_pairs.bonus + excluded.bonus,
            games = public.beloelo_pairs.games + 1;
    end loop;
  end if;

  if cardinality(v_persistent_keys) > 0 then
    for v_idx in 1..cardinality(v_persistent_keys) loop
      v_key := v_persistent_keys[v_idx];
      v_a := (v_change_map ->> v_key)::double precision;
      v_r := (v_rating_map ->> v_key)::double precision + v_a;
      update public.beloelo_players
         set rating = v_r,
             games = games + 1,
             updated_at = now()
       where player_key = v_key
       returning rating, games into v_r, v_g;
      v_rating_map := jsonb_set(v_rating_map, array[v_key], to_jsonb(v_r), true);
      v_games_map := jsonb_set(v_games_map, array[v_key], to_jsonb(v_g), true);
    end loop;
  end if;

  return jsonb_build_object(
    'applied', true,
    'ratings', v_rating_map,
    'changes', v_change_map,
    'games', v_games_map
  );
end;
$$;

revoke all on function public.beloelo_apply_game(text, jsonb, numeric, numeric) from public;
grant execute on function public.beloelo_apply_game(text, jsonb, numeric, numeric)
  to anon, authenticated;
