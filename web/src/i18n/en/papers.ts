// Research papers: the Papers page, a paper's reading card and its crossings with projects and ideas
export default {
  "{a} à {b}": "{a} to {b}",
  "p. {n}": "p. {n}",
  "Seul le résumé des auteurs a été lu : le PDF n'était pas accessible. « Retraiter » réessaie.":
    "Only the authors' abstract was read: the PDF couldn't be reached. “Reprocess” tries again.",
  "La fin du texte n'a pas été lue : il est trop long.": "The end of the text wasn't read: it is too long.",
  "Pages non lues : {pages}.": "Pages not read: {pages}.",
  "Nouvelle lecture du papier en cours…": "Reading the paper again…",
  "Lecture du papier en cours…": "Reading the paper…",
  "Le papier n'a pas pu être lu : {error}": "The paper couldn't be read: {error}",
  "Le problème": "The problem",
  "La méthode": "The method",
  "Les résultats": "The results",
  "à vérifier dans le PDF": "check it in the PDF",
  "Les limites": "The limits",
  "À connaître": "Worth knowing",
  "À lire toi-même": "Read it yourself",
  "C'est un papier": "It's a paper",
  "Ce n'est pas un papier": "It's not a paper",

  "Croisements": "Crossings",
  "Projet": "Project",
  "Idée": "Idea",
  "Ton avis sur le lien avec {title}": "Your verdict on the link with {title}",
  "Utile": "Useful",
  "Pas utile": "Not useful",
  "« {title} » écarté.": "“{title}” dismissed.",
  "Aucun croisement utile.": "No useful crossing.",
  "Comparaison avec tes projets et tes idées à venir.": "Not compared with your projects and ideas yet.",
  "Tes projets et tes idées ne sont pas encore lus dans Notion.": "Your projects and ideas aren't read from Notion yet.",
  "Voir pourquoi": "See why",

  "Claude lit chaque papier en entier, t'en fait une fiche, et cherche ce qu'il change pour tes projets et tes idées.":
    "Claude reads each paper in full, writes you a card, and looks for what it changes for your projects and ideas.",
  "papier": "paper",
  "papiers": "papers",
  "{a} sur {b}": "{a} of {b}",
  "croisements utiles, parmi ceux que tu as jugés": "useful crossings, among those you judged",
  "croisement jugé": "crossings judged",
  "par papier, en moyenne": "per paper, on average",
  "Partage un lien arXiv, il arrive ici tout seul. Pour un papier en PDF, ouvre sa fiche et choisis « C'est un papier ».":
    "Share an arXiv link and it lands here by itself. For a paper in PDF, open its card and choose “It's a paper”.",
  "lecture en échec": "couldn't be read",
  "lecture en cours…": "being read…",
  "croisement": "crossing",
  "croisements": "crossings",
  "Projets": "Projects",
  "Idées": "Ideas",
  "Notion refuse l'accès à ta base {name}. Dans Notion, ouvre son menu « … », puis Connexions, et ajoute la connexion de la KB. Nouvel essai dans l'heure.":
    "Notion refuses access to your {name} database. In Notion, open its “…” menu, then Connections, and add the KB's connection. It will be tried again within the hour.",
  "Notion refuse le jeton de la KB : ta base {name} n'est pas lue. Vérifie NOTION_TOKEN.":
    "Notion refuses the KB's token: your {name} database isn't read. Check NOTION_TOKEN.",
  "Ta base {name} n'a pas pu être lue en entier : {detail}": "Your {name} database couldn't be read in full: {detail}",
  "Pour croiser tes papiers avec Notion, colle le lien de la base dans cette variable du serveur : {vars}.":
    "To compare your papers with Notion, paste the database's link in this server variable: {vars}.",
  "La dernière comparaison a échoué : {error}. Nouvel essai dans l'heure.":
    "The last comparison failed: {error}. It will be tried again within the hour.",
  "projet ou idée trop peu décrit, pas comparé": "project or idea that says too little, not compared",
  "projets ou idées trop peu décrits, pas comparés": "projects or ideas that say too little, not compared",
  "Deux phrases dans leur page Notion suffisent.": "Two sentences on their Notion page are enough.",
} as Record<string, string>;
