-- BeloElo : classement des bots et des comptes humains, mis à jour en fin de
-- partie par une fonction atomique et idempotente.
--
-- Modèle :
--   * beloelo_players : une ligne par joueur classé.
--       player_key = 'bot:<id>' pour un bot, 'user:<uuid>' pour un compte.
--       Les invités ne sont jamais persistés (note transitoire 1500).
--   * beloelo_pairs   : bonus de synergie par paire, clé (player_a, player_b)
--                       triée (player_a <= player_b).
--   * beloelo_games   : journal des parties déjà appliquées (anti-doublon).
--
-- Les bots sont initialisés avec les notes de la simulation de 20 000 parties
-- par bot (formalisme_coinche/experiments/results/beloelo/final_ranking.csv).
-- Idempotent : peut être rejoué.

-- ------------------------------------------------------------------
-- Tables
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

-- ------------------------------------------------------------------
-- Graine : notes BeloElo des bots (simulation 20 000 parties / bot)
-- ------------------------------------------------------------------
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

-- ------------------------------------------------------------------
-- Sécurité (RLS) : lecture publique des bots, lecture de son propre
-- compte connecté, aucune écriture directe.
-- ------------------------------------------------------------------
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

-- ------------------------------------------------------------------
-- Mise à jour atomique d'une partie terminée
-- ------------------------------------------------------------------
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

  -- Valide les 4 sièges (0,1,2,3) dans l'ordre : équipe A = sièges 0 et 2,
  -- équipe B = sièges 1 et 3.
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

  -- Un appelant connecté doit être l'un des participants humains ; un appel
  -- anonyme n'est accepté que pour une partie sans compte humain.
  if cardinality(v_human_ids) > 0 then
    if v_uid is null or not (v_uid = any(v_human_ids)) then
      raise exception 'appelant non autorisé pour cette partie' using errcode = '42501';
    end if;
  end if;

  -- Anti-doublon : la première application gagne, les suivantes ne font rien.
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

  -- Charge les notes de départ des joueurs persistants (bots et comptes),
  -- en dédupliquant les identifiants répétés dans plusieurs sièges.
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

  -- Note d'équipe = moyenne des deux sièges + max(0, bonus de paire).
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

  -- Changements par siège, puis agrégation par clé joueur (un même bot peut
  -- occuper plusieurs sièges, y compris dans les deux équipes).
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

  -- Bonus de paire : moyenne des gains des deux sièges de l'équipe, cumulée
  -- pour les paires entièrement persistantes (jamais pour un invité).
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

  -- Applique une seule fois le changement agrégé et incrémente les parties
  -- jouées une seule fois par clé distincte.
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
