#!/usr/bin/env python

import argparse
import copy
import feedparser
import graphAnnotate
import gzip
import importlib
import json
import math
import os
import re
import shutil
import spacy
import sys
import time
import util

from datetime import datetime
from dateparser import parse as parseDateStr
from GraphStories import GraphStories
from multiprocessing import Pool
from os.path import dirname, abspath
from random import randint
from subprocess import check_output

from util import archiveNowProxy
from util import clean_html
from util import dereferenceURI
from util import dumpJsonToFile
from util import expandUrl
from util import expandURIs
from util import extractFavIconFromHTML
from util import extractPageTitleFromHTML
from util import genericErrorInfo
from util import getConfigParameters
from util import getDedupKeyForURI
from util import getDictFromFile
from util import getDomain
from util import getFromDict
from util import get_spacy_entities
from util import get_top_k_terms
from util import getURIHash
from util import isExclusivePunct
from util import isStopword
from util import parseStrDate
from util import readTextFromFile
from util import sanitizeText
from util import setInDict
from util import writeTextToFile

globalConfig = {'graphName': ''}
#experiment - start
#experiment - end

def getDailyLogFolder(date=''):

    #logs/<graph name>/<UTC date>/ holds errors.txt, summary.txt and empty-fields.txt; '' until the graph name is known
    if( len(globalConfig['graphName']) == 0 ):
        return ''

    if( len(date) == 0 ):
        date = datetime.utcnow().strftime('%Y-%m-%d')

    logFolder = f"{args.data_path}logs/{globalConfig['graphName']}/{date}/"
    os.makedirs(logFolder, exist_ok=True)

    return logFolder

def getErrorFile():

    #also used by util.genericErrorInfo, so errors caught in util.py reach errors.txt too
    try:
        logFolder = getDailyLogFolder()
        return logFolder + 'errors.txt' if logFolder != '' else ''
    except:
        return ''

def createErrorFile():

    #logging only: an empty errors.txt means the pass ran and nothing was caught
    try:
        errorFile = getErrorFile()
        if( errorFile != '' ):
            open(errorFile, 'a').close()
    except:
        pass

def pruneLogFolders(keepDays=7):

    #keeps the newest keepDays day folders under logs/<graph name>/ and deletes the rest; graphs/ is never touched
    try:
        if( len(globalConfig['graphName']) == 0 ):
            return

        graphLogFolder = f"{args.data_path}logs/{globalConfig['graphName']}/"
        dayFolders = sorted([ f for f in os.listdir(graphLogFolder) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', f) and os.path.isdir(graphLogFolder + f) ])

        for f in dayFolders[:-keepDays]:
            print('\tpruneLogFolders(): deleting old log folder', graphLogFolder + f, flush=True)
            shutil.rmtree(graphLogFolder + f)
    except:
        localErrorHandler()

def localErrorHandler():

    genericErrorInfo( getErrorFile() )

def logEmptyField(field, reason, **details):

    #logging only: prints an EMPTY_FIELD line and appends it to a daily file, must never stop a run
    try:
        line = f"EMPTY_FIELD field={field} reason={reason}"
        for key, value in details.items():
            line += f' {key}={value!r}' if isinstance(value, str) and ' ' in value else f' {key}={value}'

        print(line, flush=True)

        logFolder = getDailyLogFolder()
        if( logFolder == '' ):
            return

        now = datetime.utcnow()
        with open(f'{logFolder}empty-fields.txt', 'a') as outfile:
            outfile.write( now.strftime('%Y-%m-%dT%H:%M:%SZ ') + line + '\n' )
    except:
        localErrorHandler()

def getPageBlocker(html, title, link):

    #logging only: guesses whether a downloaded page is a bot check instead of the article; '' if it doesn't look like one
    try:
        html = html.lower()
        title = title.strip().lower()

        if( title in ['just a moment...', 'attention required! | cloudflare'] or 'challenge-platform' in html or 'cf-chl' in html ):
            return 'cloudflare'

        if( 'access to this page has been denied' in title or 'px-captcha' in html or 'perimeterx' in html ):
            return 'perimeterx'

        if( 'captcha-delivery.com' in html or 'datadome' in html ):
            return 'datadome'

        if( 'captcha' in title or 'access denied' in title or 'are you a robot' in title ):
            return 'unknown'

        #a small page titled with just the site name, e.g. 'nytimes.com', is usually a bot check
        domain = getDomain(link)
        if( len(html) < 2000 and domain != '' and title in [domain, 'www.' + domain] ):
            return 'unknown'
    except:
        localErrorHandler()

    return ''

def setupDataFolder(dataPath):

    '''
        Creates the output folders in the data folder, so nothing has to be set up before the first run.
        Exits early if the data folder is not writable, instead of failing later in the run.
    '''

    for folder in ['graphs', 'logs']:
        try:
            os.makedirs(dataPath + folder, exist_ok=True)
        except:
            sys.exit(f'ERROR: could not create {dataPath}{folder}/ (check that the data folder exists and is writable): {sys.exc_info()[1]}')

    if( os.access(dataPath, os.W_OK) is False ):
        sys.exit(f'ERROR: data folder {dataPath} is not writable')

    print('\tdata folder ready:', dataPath)

def workingFolder():
    return dirname(abspath(__file__)) + '/'

def getMementoRSSFeed(uri):

    if( len(uri) == 0 ):
        return '', {}

    rssMemento = archiveNowProxy(uri)
    id_rssMemento = ''
    rssFeed = {}
    
    indx = rssMemento.rfind('/http')
    if( indx != -1 ):
        id_rssMemento = rssMemento[:indx] + 'id_' + rssMemento[indx:]

    if( len(id_rssMemento) != 0 ):
        try:
            rssXML = dereferenceURI(id_rssMemento, 0)    
            #rssFeed = feedparser.parse(id_rssMemento)
            
            if( len(rssXML) != 0 ):
                rssFeed = feedparser.parse(rssXML)
        except:
            localErrorHandler()

    return id_rssMemento, rssFeed

def fetchLinksFromFeeds(uri, countOfLinksToGet=1, archiveRSSFlag=True, threadPoolCount=5):

    '''
        For news sources with rss links, get countOfLinksToGet links from uri

        param uri: rss link for source to dereference
        param countOfLinksToGet: the number of news links to extract for uri
    '''

    print('\tfetchLinksFromFeeds(), countOfLinksToGet:', countOfLinksToGet)
    
    uri = expandUrl(uri)
    uri = uri.strip()
    if( len(uri) == 0 ):
        return [], {}

    print('\t\turi:', uri)

    '''
        websites format:
        [
            {
                link: val,
                title: val,
                published: val
            },
        ]
    
    '''

    links = []
    verbose = False

    #attempt to process memento of rss - start
    if( archiveRSSFlag ):
        id_rssMemento, rssFeed = getMementoRSSFeed(uri)
    else:
        print('\t\tarchiveRSSFlag False')
        id_rssMemento = ''
        rssFeed = {}
    #attempt to process memento of rss - end

    if( len(rssFeed) == 0 ):
        #here means that for some reason it was not possible to process rss memento, so use live version

        for i in range(3):
            #sometime dereferenceURI times out on the first try, so try again
            print(f'\t\t{i+1} of 3 deref rss: use uri-r:', i, uri)
            rssXML = dereferenceURI(uri, 0)
            print('\t\trssXML.len/type:', len(rssXML))
            if( len(rssXML) != 0 ):
                break
        
        try:
            #rssFeed = feedparser.parse(uri)
            if( len(rssXML) != 0 ):
                rssFeed = feedparser.parse(rssXML)
        except:
            localErrorHandler()
    else:
        print('\t\trss: use uri-m:', id_rssMemento)

    if( len(rssFeed) == 0 ):
        return [], {}
    

    #sort rss feed in reverse chronological order  - start
    for e in rssFeed.entries:
        parsed_date = ''
        published = e.get('published', '')
        try:
            #some feeds have entries without a published date; those sort last (same as before, without logging an error)
            parsed_date = parseDateStr( published )
            parsed_date = '' if parsed_date is None else parsed_date.strftime('%Y-%m-%dT%H:%M:%S')
        except:
            localErrorHandler()
            logEmptyField('published', 'parse_error', feed=uri, link=e.get('link', ''), value=published)

        if( published == '' ):
            #list the date-like fields the entry does have, to see if another one could be used
            dateFields = [ k for k in e.keys() if 'date' in k or k in ['updated', 'created', 'expired'] ]
            logEmptyField('published', 'missing_in_entry', feed=uri, link=e.get('link', ''), date_fields=','.join(dateFields))
        elif( parsed_date == '' ):
            logEmptyField('published', 'unparseable', feed=uri, link=e.get('link', ''), value=published)
        e['published_fmt'] = parsed_date
    rssFeed.entries = sorted(rssFeed.entries, key=lambda x: x['published_fmt'], reverse=True)
    #sort rss feed in reverse chronological order  - end

    
    urisToExpand = []
    for i in range(len(rssFeed.entries)):
        entry = rssFeed.entries[i]

        tempDict = {}
        if( 'link' not in entry ):
            continue

        urisToExpand.append(entry['link'])
        tempDict['title'] = ''
        tempDict['published'] = ''
        tempDict['link'] = entry['link']
        tempDict['rss-uri-m'] = id_rssMemento
        
        tempDict['title'] =  entry.get('title', '')
        tempDict['published'] = entry.get('published', '')
        
        #get largest text content - start
        tempDict['content'] = entry.get('content', [{'value': ''}])[0].get('value', '')
        for j in range( 1, len(entry.get('content', [])) ):
            if( len(entry['content'][j].get('value', '')) > len(tempDict['content']) ):
                tempDict['content'] = entry['content'][j]['value']
        #get largest text content - end
        tempDict['summary'] = entry.get('summary', '')
            
        links.append(tempDict)

        if( len(links) == countOfLinksToGet ):
            break

    
    if( len(urisToExpand) != 0 ):
        
        urisToExpand = expandURIs(urisToExpand, threadCount=threadPoolCount)
        if( len(urisToExpand) == len(links) ):
            for i in range( len(urisToExpand) ):
                links[i]['link'] = urisToExpand[i]

    return links, rssFeed

def getSourcesFromRSS(rssLinks, maxLinksToExtractPerSource=1, archiveRSSFlag=True, threadPoolCount=5):

    globalConfig['failedFeeds'] = []

    if( len(rssLinks) == 0 or maxLinksToExtractPerSource < 1 ):
        return {}, {}

    dedupDict = {}
    '''
        sourcesDict format:
        {
            domain_x: {link: link, ...},
            domain_y-0: {link: link, ...},
            domain_y-1: {link: link, ...}
        }
    '''
    sourcesDict = {}
    sourcesCountDict = {}
    sourcesToRename = {}
    domainRSSFeedsDict = {}
    throttle = 0
    
    '''
    print('DEBUG SETTING rssLinks, maxLinksToExtractPerSource')
    maxLinksToExtractPerSource = 3
    rssLinks = [
        {'rss': 'https://www.washingtonexaminer.com/section/news/feed', 'custom': {'node-details': {'type': 'left', 'color': 'blue', 'annotation': 'polarity'}}}
    ]
    '''

    for rssDict in rssLinks:

        if( throttle > 0 and archiveRSSFlag ):
            print('\n\tgetSourcesFromRSS(): throttle IA, sleep:', throttle)
            time.sleep(throttle)

        prevNow = datetime.now()        
        links, rssFeed = fetchLinksFromFeeds(rssDict['rss'].strip(), maxLinksToExtractPerSource, archiveRSSFlag=archiveRSSFlag, threadPoolCount=threadPoolCount)
        
        if( len(links) == 0 ):
            globalConfig['failedFeeds'].append( rssDict['rss'].strip() )
            print(f"FEED_FAILED feed={rssDict['rss'].strip()}", flush=True)

        for uriDict in links:
            
            uriDict['link'] = uriDict['link'].strip()
            domain = getDomain(uriDict['link'], includeSubdomain=True)
            if( len(domain) == 0 ):
                continue

            uriDedupKey = getDedupKeyForURI( uriDict['link'] )
            if( uriDedupKey in dedupDict ):
                continue

            dedupDict[uriDedupKey] = True

            domainRSSFeedsDict.setdefault(domain, rssFeed)
            sourcesCountDict.setdefault(domain, -1)
            sourcesCountDict[domain] += 1

            #sourcesCountDict[domain] is count of domain instances already seen
            domainOrDomainCountKey = ''
            if( sourcesCountDict[domain] == 0 ):
                domainOrDomainCountKey = domain
            else:
                domainOrDomainCountKey = domain + '-' + str(sourcesCountDict[domain])
                sourcesToRename[domain] = True

            tempDict = {}
            for key, value in uriDict.items():
                tempDict[key] = value

            #transfer custom properties from rss - start
            if( 'custom' in rssDict ):
                for key, value in rssDict['custom'].items():
                    if( isinstance(value, dict) ):
                        tempDict[key] = copy.deepcopy(value)
                    else:    
                        tempDict[key] = value
            #transfer custom properties from rss - end

            sourcesDict[ domainOrDomainCountKey ] = tempDict
            #sourcesDict[ domainOrDomainCountKey ] = {'link': uri, 'title': uriDict['title'], 'published': uriDict['published'], 'label': rssDict['label']}
        
        delta = datetime.now() - prevNow
        if( delta.seconds < 1 ):
            throttle = 1

    print(f"FEED_SUMMARY total={len(rssLinks)} ok={len(rssLinks) - len(globalConfig['failedFeeds'])} failed={len(globalConfig['failedFeeds'])}", flush=True)

    #rename first instance of source with multiple instance as source-0 - start
    for domain in sourcesToRename:
        domainLink = sourcesDict[domain]['link']
        sourcesDict[domain + '-0'] = sourcesDict.pop(domain)
    #rename first instance of source with multiple instance as source-0 - end
   

    return sourcesDict, domainRSSFeedsDict

'''
    mimics getEntitiesFromText to get 2d array of token and token class, e.g.,
    for text = 'Alexandre Desplat' and token class = 'TITLE'
    [
        ['Alexandre', 'TITLE'], 
        ['Desplat', 'TITLE']
    }
'''
def getTokenLabelsForText(text, label):

    if( len(text) == 0 or len(label) == 0 ):
        return []

    labeledTokens = []
    text = re.findall(r'(?u)\b[a-zA-Z\'\’-]+[a-zA-Z]+\b|\d+[.,]?\d*', text)

    for tok in text:
        tok = tok.strip()
        
        if( tok == '' or isExclusivePunct(tok) is True or isStopword(tok) is True ):
            continue

        labeledTokens.append({ 'entity': tok, 'class': label })

    return labeledTokens

def parallelNERNew(inputDict):

    nlp = spacy.load('en_core_web_sm')
    spacy_doc = nlp( inputDict['text'] )
    doc_len = len(spacy_doc)

    if( doc_len < 100 ): # this should potentially be changed to just grab the full document length
        return {
            'entitiesList': [],
            'id': inputDict['id']
        }

    top_k_terms = get_top_k_terms( [ t.text for t in spacy_doc], inputDict['addTopKTermsFlag'] )

    return { 
        'entitiesList': get_spacy_entities(spacy_doc.ents, top_k_terms=top_k_terms, base_ref_date=datetime.now(), labels_lst=list(nlp.get_pipe('ner').labels), output_2d_lst=False), 
        'id': inputDict['id'] 
    }

def setSourceDictDetails(sourceDict):

    sourceDict.setdefault('title', '')
    sourceDict['text'] = ''
    sourceDict['favicon'] = ''
    sourceDict['entities'] = []
    if( 'node-details' not in sourceDict ):
        sourceDict['node-details'] = {}
    sourceDict['extraction-time'] = ''

def parallelTextProcHelper(inputDict):

    source = inputDict['source']
    link = inputDict['link']
    paramsDict = inputDict['paramsDict']
    print(inputDict['printMsg'])

    rss_content = inputDict.get('content', '')
    rss_summary = inputDict.get('summary', '')

    result = {
        'text': '',
        'favicon': '',
        'text_src': 'no_op',
        'id': source,
        'title': inputDict.get('title', '').strip(),
        'addTopKTermsFlag': paramsDict['addTopKTermsFlag']
    }

    #clean both RSS texts and count tokens with the same English tokenizer the NER step uses
    tokenizer = spacy.blank('en')
    content_text = clean_html(rss_content, method='nltk')
    summary_text = clean_html(rss_summary, method='nltk')
    content_tokens = len(tokenizer(content_text))
    summary_tokens = len(tokenizer(summary_text))

    if( content_tokens > summary_tokens ):
        rss_text = content_text
        rss_tokens = content_tokens
        result['text_src'] = 'content'
    else:
        rss_text = summary_text
        rss_tokens = summary_tokens
        result['text_src'] = 'summary'


    #RSS text with more than 100 tokens is enough for NER; otherwise fetch the page
    if( rss_tokens >= 100 ):
        result['text'] = rss_text
    else:
        if( paramsDict['debugFlag'] and paramsDict['cacheFlag'] ):
            html = derefURICache( link )
        else:
            html = dereferenceURI( link, paramsDict['derefSleep'] )

        result['text'] = clean_html(html)
        result['title'] = extractPageTitleFromHTML(html)
        result['favicon'] = extractFavIconFromHTML(html, link)


    result['text'] = sanitizeText( result['text'] )

    #logging only - start
    if( not result['text'] ):
        if( rss_tokens >= 100 ):
            logEmptyField('text', 'rss_text_empty_after_sanitize', link=link, rss_tokens=rss_tokens)
        elif( not html ):
            logEmptyField('text', 'page_download_empty', link=link, rss_tokens=rss_tokens)
        else:
            blocker = getPageBlocker(html, result['title'], link)
            if( blocker != '' ):
                logEmptyField('text', 'page_blocked', link=link, blocker=blocker, rss_tokens=rss_tokens, page_chars=len(html), page_title=result['title'])
            else:
                logEmptyField('text', 'no_text_extracted_from_page', link=link, rss_tokens=rss_tokens, page_chars=len(html), page_title=result['title'])
    #logging only - end

    return result

def textProcPipeline(sources, paramsDict):

    jobsLst = []
    textColToLabel = []
    total = len(sources)

    print('\nparallelTextProcHelper():')
    for source, sourceDict in sources.items():
        
        #set defaults - start
        setSourceDictDetails(sourceDict)
        #set defaults - end
        
        printMsg = '\tderef->cleanhtml->sanitize->getfavicon {}, {} of {}'.format(source, len(jobsLst) + 1, total)
        jobsLst.append({
            'source': source,
            'link': sourceDict['link'],
            'content': sourceDict.get('content', ''),
            'summary': sourceDict.get('summary', ''),
            'paramsDict': paramsDict,
            'printMsg': printMsg
        })
    

    try:
        workers = Pool(paramsDict['threadPoolCount'])
        
        textColToLabel = workers.map(parallelTextProcHelper, jobsLst)
        
        workers.close()
        workers.join()
    except:
        localErrorHandler()
    

    for res in textColToLabel:
        if( len(res) == 0 ):
            continue

        #update sources
        source = res['id']
        sources[source]['title'] = sources[source]['title'] if res['title'].strip() == '' else res['title']
        sources[source]['text'] = res['text']
        sources[source]['favicon'] = res['favicon']

        sources[source].pop( res['text_src'], None )
        
    return textColToLabel

def getEntitiesAndEnrichSources(sources, paramsDict):

    print('\ngetEntities()')

    #check/set defaults - start
    if( 'addTopKTermsFlag' not in paramsDict ):
        paramsDict['addTopKTermsFlag'] = 0

    if( 'derefSleep' not in paramsDict ):
        paramsDict['derefSleep'] = 0

    if( 'threadPoolCount' not in paramsDict ):
        paramsDict['threadPoolCount'] = 5

    if( 'debugFlag' not in paramsDict ):
        paramsDict['debugFlag'] = False

    if( 'cacheFlag' not in paramsDict ):
        paramsDict['cacheFlag'] = False
    #check/set defaults - end


    print('\tthreadPoolCount:', paramsDict['threadPoolCount'])

    nerVersion = ''
    listOfEntities = []
    textColToLabel = textProcPipeline(sources, paramsDict)

    #print('\nDEBUG - site 1' * 100)
    try:
        workers = Pool(paramsDict['threadPoolCount'])
        print('\tNER version: Spacy v3.2.1')
        listOfEntities = workers.map(parallelNERNew, textColToLabel)
        
        #for debugging - start
        '''
        for i in range(len(textColToLabel)):
            parallelNERNew(textColToLabel[i])
        '''
        #for debugging - end

        nerVersion = f'Spacy {spacy.__version__}'
        workers.close()
        workers.join()
    except:
        localErrorHandler()
        return sources

    for entitiesDetailsDict in listOfEntities:
        
        source = entitiesDetailsDict['id']
        sources[source]['entities'] = entitiesDetailsDict['entitiesList']
        #adding title tokens could lead do duplicates, but statement kept for simplicity since there are no adverse effects
        if( len(sources[source]['entities']) != 0 ):
            #Avoid case where TITLE is the only entity class
            sources[source]['entities'] += getTokenLabelsForText( sources[source]['title'], 'TITLE' )

        sources[source]['extraction-time'] = datetime.now().isoformat()

    return sources, nerVersion

def derefURICache(uri):

    uriFilename = workingFolder() + 'html-cache/' + getURIHash(uri) + '.html'

    if( os.path.exists(uriFilename) ):
        return readTextFromFile(uriFilename)
    else:
        html = dereferenceURI( uri, 0 )
        writeTextToFile(uriFilename, html)
        return html


def runGraphStories(sources, minSim, maxIter, thresholds):

    print('\nrunGraphStories():')

    if( len(sources) == 0 ):
        print('\tsources empty, returning')
        return {}

    storiesGraph = {}
    storiesGraph['links'] = []
    storiesGraph['nodes'] = []
    storiesGraph['connected-comps'] = []
    
    for source, sourceDict in sources.items():
        
        tempDict = {}
        tempDict['id'] = source
        for detailKey, detailValue in sourceDict.items():
            tempDict[detailKey] = detailValue

        storiesGraph['nodes'].append(tempDict)
        
        '''
            print(source)
            for entity in sourceDict['entities']:
                print('\t', entity['entity'], entity['class'])
        '''

    '''
        entityDict format: 
        {
            'entity': titleTerm,
            'class': 'TITLE',
            'source': sourceDictWithEntities['name'], 
            'link': website['link'], 
            'title': website['title'], 
            'published': website['published']
        }

        storiesGraph format:
        {
            "links":
            [
            ],
            "nodes":
            [
                {
                    "id": "cnnLink-0",...,"entities": [{entityDict}]
                },
                {
                    "id": "foxLink",...,"entities": [{entityDict}]
                },
                ...
            ]
        }
    '''
    #minSim; 1 means 100% match. opposite similarityThreshold
    graphStories = GraphStories(storiesGraph, minSim, maxIter, thresholds['graph-building-thresholds'])
    storiesGraph = graphStories.graphStories()
    return storiesGraph

def censorGraphStories(sources):

    if( len(sources) == 0 ):
        return {}

    for i in range(0, len(sources['nodes'])):
        if( 'entities' in sources['nodes'][i] ):
            del sources['nodes'][i]['entities']

        if( 'text' in sources['nodes'][i] ):
            del sources['nodes'][i]['text']

    return sources

def recusiveSetDefault(defaultConfig, config, count=0, parents=[]):

    '''
        Responsible for transfering default key/values from defaultConfig to config when absent,
        by recursively checking if keys are present, and indexing with ancestor keys. E.g., the ancestor
        keys of thread-pool-count below is ['entity-parameters']['thread-pool-count']:
        
        entity-parameters 0
            add-title-class 1
            add-top-k-terms-flag 1
            thread-pool-count 1

        But this function collapses the key indexing as such: ['entity-parameters', 'thread-pool-count']:

        FROM:

        history-count 0
        sleep-seconds 0
        debug-flag 0
        censor-flag 0
        output-folder 0
        entity-parameters 0
            add-title-class 1
            add-top-k-terms-flag 1
            thread-pool-count 1
        graph-parameters 0
            graph-building-thresholds 1
                distance-metric 2
                jaccard-weight 2
                overlap-weight 2
            event-thresholds 1
                min-avg-degree 2
                min-unique-source-count 2
            max-iterations 1
            min-sim 0
        feed-parameters 0
            max-extract-links-count 1
            feeds 1

        TO:

        history-count 0 ['history-count']
        sleep-seconds 0 ['sleep-seconds']
        debug-flag 0 ['debug-flag']
        censor-flag 0 ['censor-flag']
        output-folder 0 ['output-folder']
        entity-parameters 0 ['entity-parameters']
            add-title-class 1 ['entity-parameters', 'add-title-class']
            add-top-k-terms-flag 1 ['entity-parameters', 'add-top-k-terms-flag']
            thread-pool-count 1 ['entity-parameters', 'thread-pool-count']
        graph-parameters 0 ['graph-parameters']
            graph-building-thresholds 1 ['graph-parameters', 'graph-building-thresholds']
                distance-metric 2 ['graph-parameters', 'graph-building-thresholds', 'distance-metric']
                jaccard-weight 2 ['graph-parameters', 'graph-building-thresholds', 'jaccard-weight']
                overlap-weight 2 ['graph-parameters', 'graph-building-thresholds', 'overlap-weight']
            event-thresholds 1 ['graph-parameters', 'event-thresholds']
                min-avg-degree 2 ['graph-parameters', 'event-thresholds', 'min-avg-degree']
                min-unique-source-count 2 ['graph-parameters', 'event-thresholds', 'min-unique-source-count']
            max-iterations 1 ['graph-parameters', 'max-iterations']
            sim-sim 0 ['graph-parameters', 'min-sim']
        feed-parameters 0 ['feed-parameters']
            max-extract-links-count 1 ['feed-parameters', 'max-extract-links-count']
            feeds 1 ['feed-parameters', 'feeds']
    '''
    if( len(defaultConfig) == 0 ):
        return

    tabs = '\t' * count 
    if( isinstance(defaultConfig, dict) ):
        for key, value in defaultConfig.items():

            if( count == 0 ):
                #reset and add since at level 0 there's no parent e.g, history-count
                parents = []
                parents.append(key)
            else:
                #here means a parent exists
                if( count < len(parents) ):
                    #here means a previous child at the same level has been added, so override, e.g, ['entity-parameters', 'add-title-class'] was added, so override with ['entity-parameters', 'add-top-k-terms-flag ']
                    parents[count] = key
                    
                    #here means that a from another parent at a higher level has been added, so remove since this child does not belong to the lineage: e.g, going from
                    #['graph-parameters', 'graph-building-thresholds', 'overlap-weight'] to ['graph-parameters', 'event-thresholds'], so remove everything after current child
                    if( parents[count] !=  parents[-1] ):
                        parents = parents[:count+1]
                else:
                    #here means child has not been added
                    parents.append(key)
            
            #feed shall not be copied
            if( parents[-1] != 'feeds' ):
                if( getFromDict(config, parents) is None ):
                    setInDict(config, parents, value)
                
                #print(tabs + key, count, parents)

                if( isinstance(value, dict) ):
                        recusiveSetDefault(value, config=config, count=count+1, parents=parents)
                elif( isinstance(value, list) ):
                    for entry in value:
                        recusiveSetDefault(entry, config=config, count=count+1, parents=parents)
    
    elif( isinstance(defaultConfig, list) ):
        for entry in defaultConfig:
            recusiveSetDefault(entry, config=config, count=count+1, parents=parents)

def addSkipEntities( sources, skipTheseEntities ):

    if( len(skipTheseEntities) == 0 ):
        return

    for source, sourceDict in sources.items():
        
        allEnts = sourceDict.pop('entities')
        sourceDict['entities'] = []
        sourceDict['other-entities'] = []

        for ent in allEnts:
            if( ent['class'] in skipTheseEntities ):
                sourceDict['other-entities'].append(ent)
            else:
                sourceDict['entities'].append(ent)

def genGraph(defaultConfig, config):
    
    print('\ngenGraph():')

    if( len(defaultConfig) == 0 or len(config) == 0 ):
        print('\texiting since defaultConfig or config empty')
        print('\tdefaultConfig.len\config.len:', len(defaultConfig), len(config))
        return

    recusiveSetDefault(defaultConfig, config)
    print('\tdebug-flag:', config['debug-flag'])

    thresholds = {}
    thresholds['graph-building-thresholds'] = config['graph-parameters']['graph-building-thresholds']
    thresholds['event-thresholds'] = config['graph-parameters']['event-thresholds']

    entityBuildingParams = {}
    entityBuildingParams['addTopKTermsFlag'] = config['entity-parameters']['add-top-k-terms-flag']
    entityBuildingParams['threadPoolCount'] = config['entity-parameters']['thread-pool-count']
    entityBuildingParams['debugFlag'] = config['debug-flag']
    entityBuildingParams['cacheFlag'] = config['cache-html-flag']

    print('\twould skip entities in clustering:', config['clust-skip-ent-classes'])

    sources, domainRSSFeedsDict = getSourcesFromRSS( config['feed-parameters']['feeds'], maxLinksToExtractPerSource=config['feed-parameters']['max-extract-links-count'], threadPoolCount=entityBuildingParams['threadPoolCount'] )    
    sources, nerVersion = getEntitiesAndEnrichSources(sources, entityBuildingParams)
    addSkipEntities( sources, config['clust-skip-ent-classes'] )
    sources = runGraphStories(sources, minSim=config['graph-parameters']['min-sim'], maxIter=config['graph-parameters']['max-iterations'], thresholds=thresholds)
    
    if( config['debug-flag'] ):
        importlib.reload(graphAnnotate)

    if( len(config['annotation']) != 0 ):
        sources = graphAnnotate.annotate( selector=config['annotation'], storiesGraph=sources, eventThresholds=thresholds['event-thresholds'] )

    sources['ner-version'] = nerVersion
    #config['rss-feeds'] = {}#domainRSSFeedsDict
    sources['timestamp'] = datetime.utcnow().isoformat() + 'Z'

    passSummary = getPassSummary( config['name'], len(config['feed-parameters']['feeds']), sources )

    if( config['censor-flag'] ):
        sources = censorGraphStories(sources)

    settings = {    
        'debug-flag': config['debug-flag'],
        'timestamp': sources['timestamp'],
        'name': config['name'],
        'history-count': config['history-count']
    }
    
    writeGraph( settings, sources )
    writePassSummary( settings, passSummary )
    createErrorFile()
    pruneLogFolders( config["log-days-to-keep"] )

def getPassSummary(graphName, feedCount, storiesGraph):

    #logging only: must never stop a graph from being written
    try:
        nodes = storiesGraph.get('nodes', [])
        noEntityStories = [ n for n in nodes if len(n.get('entities', [])) == 0 ]
        failedFeeds = globalConfig.get('failedFeeds', [])

        for story in noEntityStories:
            print(f"ARTICLE_NO_ENTITIES url={story.get('link', '')}", flush=True)

            #same tokenizer and 100-token cutoff as the NER step (parallelNERNew)
            text = story.get('text', '') or ''
            tokens = len(spacy.blank('en')(text))
            if( len(text) == 0 ):
                reason = 'no_text'
            elif( tokens < 100 ):
                reason = 'under_100_tokens'
            else:
                reason = 'none_found'
            logEmptyField('entities', reason, link=story.get('link', ''), tokens=tokens, text_chars=len(text))

        for story in nodes:
            if( len(story.get('title', '').strip()) == 0 ):
                logEmptyField('title', 'no_title_in_feed_or_page', link=story.get('link', ''))

        summary = f"feeds_ok={feedCount - len(failedFeeds)} feeds_failed={len(failedFeeds)}"
        summary += f" stories={len(nodes)} stories_no_entities={len(noEntityStories)} links={len(storiesGraph.get('links', []))}"
        summary += f" failed_feeds={','.join(failedFeeds)}"
        return summary
    except:
        localErrorHandler()

    return ''

def writePassSummary(settings, passSummary):

    #logging only: appends one line per pass to a daily file, must never fail the job
    try:
        if( len(passSummary) == 0 ):
            return

        #same UTC date as the folders under graphs/
        logFolder = getDailyLogFolder( settings['timestamp'].split('T')[0] )
        if( logFolder == '' ):
            return

        with open(f'{logFolder}summary.txt', 'a') as outfile:
            outfile.write( settings['timestamp'].split('.')[0].rstrip('Z') + 'Z ' + passSummary + '\n' )
    except:
        localErrorHandler()

def writeGraph(settings, sources):

    print('\nwriteGraph()')

    try:
        outputPath = f'{args.data_path}graphs/' + settings['name'] + '/'
        if( settings['debug-flag'] ):
            dumpJsonToFile( outputPath + 'graph.json', sources )
            return

        defaultGraphIndexDict = {'refresh-seconds': 300}

        #create folders if not exist - start
        date = settings['timestamp'].split('T')[0].split('-')
        os.makedirs(outputPath + date[0] + '/' + date[1] + '/' + date[2] + '/', exist_ok=True)
        
        oneDayGraphFileName = '{}{}/{}/{}/graphs-'.format( outputPath, date[0], date[1], date[2] )
        oneDayGraphFileName += '{}-{}-{}.jsonl.gz'.format( date[0], date[1], date[2] )

        oneDayOffsetFileName = '{}{}/{}/{}/byte-offsets-'.format( outputPath, date[0], date[1], date[2] )
        oneDayOffsetFileName += '{}-{}-{}.txt'.format( date[0], date[1], date[2] )
        
        offset_outfile = open(oneDayOffsetFileName, 'a')
        with open(oneDayGraphFileName, 'ab') as outfile:
            sources = json.dumps(sources, ensure_ascii=False) + '\n'
            sources = sources.encode()
            
            #new - start
            start_offset = outfile.tell()
            compressed_sources = gzip.compress(sources)
            outfile.write(compressed_sources)
            end_offset = outfile.tell() - 1

            offset_outfile.write( '{}, {}, {}\n'.format(settings['timestamp'], start_offset, end_offset) )
            #new - end

        offset_outfile.close()
    except:
        localErrorHandler()

def getGraphMaxAvgDeg(graph):

    if( 'connected-comps' not in graph ):
        return -1

    maxAvgDegree = -1
    for conComp in graph['connected-comps']:
        
        if( conComp['avg-degree'] > maxAvgDegree ):
            maxAvgDegree = conComp['avg-degree']

    return maxAvgDegree

def getUpdateNextGraphIndex_obsolete(historyCount, graphIndexFilename):
    
    graphIndex = readTextFromFile( graphIndexFilename ).strip()
    
    if( len(graphIndex) == 0 ):
        graphIndex = -1
    else:
        graphIndex = int(graphIndex)

    graphIndex += 1
    if( graphIndex >= historyCount ):
        graphIndex = 0

    writeTextToFile( graphIndexFilename, str(graphIndex) )
    return str(graphIndex)

def sleepCountDown(seconds):
    for i in range(seconds, 0, -1):
        time.sleep(1)
        sys.stdout.write(str(i)+' ')
        sys.stdout.flush()
    print()

def recusiveGetAllKeys(myDict, count=0, parents=[]):

    if( len(myDict) == 0 ):
        return

    tabs = '\t' * count 
    if( isinstance(myDict, dict) ):
        for key, value in myDict.items():

            if( count == 0 ):
                parents = []
                parents.append(key)
            else:
                if( count < len(parents) ):
                    parents[count] = key
                    
                    if( parents[count] !=  parents[-1] ):
                        parents = parents[:count+1]
                else:
                    parents.append(key)

            print(tabs + key, count, parents)

            if( isinstance(value, dict) ):
                recusiveGetAllKeys(value, count+1, parents)
            elif( isinstance(value, list) ):
                for entry in value:
                    recusiveGetAllKeys(entry, count+1, parents)
    
    elif( isinstance(myDict, list) ):
        for entry in myDict:
            recusiveGetAllKeys(entry, count+1, parents)

def getGenericArgs():
    parser = argparse.ArgumentParser(formatter_class=lambda prog: argparse.HelpFormatter(prog, max_help_position=30), description='Generate storygraphs')
    
    parser.add_argument('-p', '--data-path', default='/data/', help='Storage location for output (graphs, logs)')
    parser.add_argument('-l', '--stay-alive', action='store_true', help='Run continuously in infinite loop')
    
    return parser

if __name__ == "__main__":

    parser = getGenericArgs()
    args = parser.parse_args()
    
    args.data_path = args.data_path.strip()
    args.data_path = args.data_path if args.data_path.endswith('/') else args.data_path + '/'
    setupDataFolder(args.data_path)
    #send errors caught in util.py to the same errors.txt
    util.defaultErrorFile = getErrorFile

    while( True ):

        mainConfigPath = workingFolder() + 'config/settings.json'
        allParameters = getConfigParameters( mainConfigPath )
        if( len(allParameters) == 0 ):
            sys.exit(f'ERROR: could not load config from {mainConfigPath} (missing, empty, or invalid JSON). See README for how to set up the config folder.')

        prevNow = datetime.now()
        
        try:
            feedsConfigPath = workingFolder() + 'config/feeds.json'
            print('\tfeedsConfigPath:', feedsConfigPath)

            feedsConfig = getConfigParameters( feedsConfigPath )
            globalConfig['graphName'] = feedsConfig['name']
            genGraph( allParameters['default-config'], feedsConfig )
        except:
            localErrorHandler()
    
        delta = datetime.now() - prevNow
        print('\tdelta seconds:', delta.seconds)

        if( args.stay_alive is not True ):
            break
        
        sleepSecondsRemaining = allParameters['default-config']['sleep-seconds'] - delta.seconds
        if( sleepSecondsRemaining > 0 ):
            print('\tsleep seconds:', sleepSecondsRemaining)
            sleepCountDown(sleepSecondsRemaining)
    
