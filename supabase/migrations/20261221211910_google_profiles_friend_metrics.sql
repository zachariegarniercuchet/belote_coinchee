-- Google accounts receive a searchable profile without exposing their email.
-- Friend lists return aggregate pair performance only for accepted friends.

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  base_name text := left(btrim(coalesce(
    nullif(new.raw_user_meta_data ->> 'username', ''),
    nullif(new.raw_user_meta_data ->> 'display_name', ''),
    nullif(new.raw_user_meta_data ->> 'full_name', ''),
    nullif(new.raw_user_meta_data ->> 'name', ''),
    nullif(split_part(coalesce(new.email, ''), '@', 1), ''),
    'Joueur'
  )), 20);
  candidate text;
  existing_username text;
  suffix integer := 0;
begin
  if base_name = '' then
    base_name := 'Joueur';
  end if;
  candidate := base_name;
  loop
    insert into public.players (username, auth_user_id)
    values (candidate, new.id)
    on conflict do nothing;
    if found then
      exit;
    end if;
    select username into existing_username
      from public.players
     where auth_user_id = new.id;
    if found then
      exit;
    end if;
    suffix := suffix + 1;
    if suffix > 999999 then
      raise exception 'impossible de créer un pseudo unique';
    end if;
    candidate := left(base_name, 20 - length(suffix::text)) || suffix::text;
  end loop;
  return new;
end;
$$;

revoke all on function public.handle_new_user() from public, anon, authenticated;

drop function if exists public.friends_list();
create function public.friends_list()
returns table (
  friendship_id uuid,
  user_id uuid,
  username text,
  status text,
  direction text,
  created_at timestamptz,
  pair_bonus double precision,
  pair_games integer,
  games_together bigint,
  wins_together bigint
)
language sql
stable
security definer
set search_path = ''
as $$
  with relations as (
    select f.id, f.status, f.created_at,
           case when f.requester_id = (select auth.uid())
                then f.addressee_id else f.requester_id end as other_id,
           case when f.requester_id = (select auth.uid())
                then 'out' else 'in' end as direction,
           p.username
      from public.friendships f
      join public.players p
        on p.auth_user_id = case when f.requester_id = (select auth.uid())
                                 then f.addressee_id else f.requester_id end
     where (select auth.uid()) in (f.requester_id, f.addressee_id)
  )
  select r.id,
         r.other_id,
         r.username,
         r.status,
         r.direction,
         r.created_at,
         case when r.status = 'accepted' then bp.bonus else null end,
         case when r.status = 'accepted' then coalesce(bp.games, 0) else 0 end,
         case when r.status = 'accepted' then coalesce(duo.games_together, 0) else 0 end,
         case when r.status = 'accepted' then coalesce(duo.wins_together, 0) else 0 end
    from relations r
    left join public.beloelo_pairs bp
      on r.status = 'accepted'
     and bp.player_a = least('user:' || (select auth.uid())::text, 'user:' || r.other_id::text)
     and bp.player_b = greatest('user:' || (select auth.uid())::text, 'user:' || r.other_id::text)
    left join lateral (
      select count(distinct a.game_id) as games_together,
             count(distinct a.game_id) filter (where a.winner_team = a.my_team) as wins_together
        from public.game_history a
        join public.game_history b on b.game_id = a.game_id
       where r.status = 'accepted'
         and a.user_id = r.other_id
         and b.user_id = (select auth.uid())
         and a.my_team = b.my_team
         and a.my_team is not null
    ) duo on true
   order by r.status desc, lower(r.username);
$$;

revoke all on function public.friends_list() from public, anon;
grant execute on function public.friends_list() to authenticated;
