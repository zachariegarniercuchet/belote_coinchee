-- Emails privés : plus de connexion par nom d'utilisateur.
--
-- La connexion se fait par email + mot de passe, ou via Google. L'email ne
-- vit plus que dans auth.users (jamais exposé par l'API) : on supprime la
-- fonction qui le retrouvait à partir d'un username et la copie dans players.

drop function if exists public.email_for_username(text);

drop trigger if exists on_auth_user_email_changed on auth.users;
drop function if exists public.handle_user_email_change();

alter table public.players drop column if exists email;

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  wanted text := nullif(btrim(new.raw_user_meta_data ->> 'username'), '');
begin
  -- Inscription email : username choisi dans le formulaire. Connexion Google :
  -- pas de username, donc pas de ligne players (l'historique utilise user_id).
  if wanted is not null then
    insert into public.players (username, auth_user_id)
    values (wanted, new.id);
  end if;
  return new;
end;
$$;

revoke all on function public.handle_new_user() from public, anon, authenticated;
