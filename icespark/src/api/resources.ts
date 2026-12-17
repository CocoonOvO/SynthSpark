import { createCachedResource } from '@/utils/cache'

import { fetchGroups } from './groups'
import { fetchLinks } from './links'
import { fetchStats } from './stats'
import { fetchTags } from './tags'

export const groupsResource = createCachedResource(fetchGroups)
export const tagsResource = createCachedResource(fetchTags)
export const linksResource = createCachedResource(fetchLinks)
export const statsResource = createCachedResource(fetchStats)
